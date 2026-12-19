"""Numbered terminal workflows for preparing and reviewing calculations."""

import configparser
import os
import shlex
import subprocess
import sys
from argparse import Namespace
from functools import partial
from pathlib import Path

from . import __version__, config, lobster, prep, slurm, vasp


PROMPT = "------------>> "
TASK_ERRORS = (OSError, ValueError, configparser.Error, subprocess.SubprocessError)
SECTIONS = {
    "1": "生成 VASP 任务文件（单任务 / 多任务 Input 批量）",
    "2": "生成 LOBSTER 任务文件（单任务 / 多任务批量）",
    "3": "结果汇总与结构提取（VASP 汇总 / ICOHP 汇总 / 提取 CONTCAR）",
}
VASP_TYPES = (
    ("opt", "结构优化"),
    ("cell", "晶胞优化 (ISIF=3)"),
    ("single", "单点能计算"),
    ("dos", "态密度 (DOS)"),
    ("freq", "频率计算"),
    ("icohp", "ICOHP / LOBSTER 前置单点"),
    ("neb", "过渡态搜索 (CI-NEB / VTST)"),
    ("dimer", "过渡态搜索 (Dimer / VTST)"),
    ("coarse", "粗优化 (VASP 5.4.1)"),
)


class _MenuExit(Exception):
    """The user chose to leave the menu."""


def _read(label=""):
    answer = input(label + PROMPT).strip()
    if answer.lower() in {"q", "quit", "exit"}:
        raise _MenuExit
    return answer


def _ask(label, default, *, hint=None):
    return _read("{} [默认 {}] ".format(label, default if hint is None else hint)) or default


def _confirm_overwrite(existing):
    names = sorted({path.as_posix() for path in existing})
    preview = "、".join(names[:5]) + (" 等" if len(names) > 5 else "")
    label = "发现 {} 个已有文件（{}），是否覆盖？ [y/N] ".format(len(names), preview)
    while True:
        answer = (_read(label) or "n").lower()
        if answer in {"y", "yes", "是"}:
            return True
        if answer in {"n", "no", "否"}:
            return False
        print("请输入 y 或 n。")


def _neb_image_count(default):
    while True:
        try:
            return vasp.positive_int(_ask("NEB 插点数", default))
        except ValueError:
            print("请输入正整数。")


def _vasp_type():
    for number, (name, label) in enumerate(VASP_TYPES, 1):
        print("  {}) {:6} — {}".format(number, name, label))
    while True:
        choice = _ask("计算类型", "1")
        if choice.isdigit() and 1 <= int(choice) <= len(VASP_TYPES):
            return VASP_TYPES[int(choice) - 1][0]
        print("请输入 1–{}。".format(len(VASP_TYPES)))


def _skip_dirs(settings):
    return os.environ.get("SKIP_DIRS", settings["vasp"]["skip_dirs"])


def _preview(detected):
    if detected:
        count = len(detected)
        preview = "、".join(directory.name for directory in detected[:10])
        print("检测到 {} 个子目录: {}{}".format(count, preview, " …" if count > 10 else ""))


def _batch_vasp_sources(root, settings, *, neb):
    inputs = sorted(path for path in root.iterdir() if path.name.lower() == "input" and path.is_dir())
    if not inputs:
        print("未找到 ./Input/ 文件夹。请将批量结构放入 ./Input/ 后重试。")
        return {}
    if len(inputs) > 1:
        raise ValueError("批量输入文件夹有歧义：{}。请只保留一个 Input/ 文件夹。"
                         .format("、".join(path.name for path in inputs)))
    sources = {}
    entries = {}
    reserved = {"input", "contcars", "incar", "script", "src", "tests", "dist", "build"}
    for path in sorted(inputs[0].iterdir()):
        if path.name.startswith("."):
            continue
        name = path.name
        if neb:
            if not path.is_dir():
                continue
            source = prep.neb_endpoints(path, settings)
            if not all(source):
                continue
        elif path.is_dir():
            source = prep.structure_source(path)
            if source is None:
                continue
        elif path.is_file() and path.suffix.lower() in prep.STRUCTURE_EXTENSIONS:
            name, source = path.stem, path
        else:
            continue
        target = root / name
        if name.lower() in reserved or target.is_symlink():
            raise ValueError("批量结构 {} 的目标目录 {} 与工作区目录冲突。请重命名该结构。".format(path, target))
        key = name.lower()
        if key in entries:
            raise ValueError("批量结构 {} 和 {} 对应同一个任务目录 {}。请重命名其中一个。"
                             .format(entries[key], path, target))
        entries[key] = path
        sources[target] = source
    if not sources:
        hint = "含 ini 和 fin 的子目录" if neb else ".vasp / .cif 文件或含结构的直接子目录"
        print("./{}/ 中没有可用结构。请添加 {} 后重试。".format(inputs[0].name, hint))
    return sources


def _existing(paths):
    return {path for path in paths if path.exists() or path.is_symlink()}


def _write_script(path, settings, config_path, solver, *, overwrite, ntasks=None,
                  default_args=(), vtst=False, coarse=False):
    args = Namespace(solver=solver, config=config_path, input=None, ntasks=ntasks,
                     vtst=vtst, coarse=coarse, binary=None, nodes=None, ntasks_per_node=None,
                     cpus_per_task=None, job_name=None, partition=None, time=None,
                     stdout=None, stderr=None, account=None)
    content = slurm.generate(args, settings, default_args=default_args)
    config.atomic_text(path, content, mode=0o755, overwrite=overwrite)
    print("已生成 {}".format(path))
    submit = "sbatch " + shlex.quote(path.name)
    if path.parent != Path("."):
        submit = "cd {} && {}".format(shlex.quote(path.parent.as_posix()), submit)
    print("下一步: " + submit)


def _job_files(root, targets, filename, write_input, settings, config_path, *,
               solver, batch, ntasks=None, vtst=False, coarse=False, extra_outputs=()):
    input_paths = [directory / filename for directory in targets]
    script = root / slurm.SOLVERS[solver][0]
    existing = _existing(input_paths + list(extra_outputs) + [script])
    overwrite = bool(existing) and _confirm_overwrite(existing)
    written = skipped = failed = 0
    usable = []
    for path in input_paths:
        if path in existing and not overwrite:
            print("保留 {}".format(path))
            skipped += 1
        else:
            try:
                summary = write_input(path.parent, force=overwrite)
            except TASK_ERRORS as error:
                _error("{}: {}".format(path, error))
                failed += 1
                continue
            print(summary or "已生成 {}".format(path))
            written += 1
        usable.append(path.parent)

    if batch:
        print("{}: 成功 {}，跳过 {}，失败 {}".format(filename, written, skipped, failed))
    if script in existing and not overwrite:
        print("保留 {}".format(script))
    elif usable:
        names = tuple("./" + directory.name for directory in usable) if batch else ()
        default_args = ("--vtst",) + names if vtst else (("--coarse",) + names if coarse else names)
        _write_script(script, settings, config_path, solver, overwrite=script in existing,
                      ntasks=ntasks, default_args=default_args, vtst=vtst, coarse=coarse)
    return int(bool(failed))


def _prepare_vasp(directory, force, *, template, settings, ntasks, neb_images, sources, batch):
    source = sources[directory]
    result = prep.prepare_vasp_directory(directory, template, settings, ntasks=ntasks,
                                         force=force, neb_images=neb_images, protect_existing=True,
                                         source=source if template != "neb" else None,
                                         endpoints=source if template == "neb" else None)
    items = [path.name for path in result.created if path.parent == directory and path not in result.fixed]
    if result.images:
        items.append("{}..{}/POSCAR".format(result.images[0].parent.name, result.images[-1].parent.name))
    fixed_label = "已固定" if template == "freq" else "已由 VASPKIT 固定"
    items.extend("{}({})".format(path.relative_to(directory).as_posix(), fixed_label)
                 for path in result.fixed)
    for note in result.notes:
        print("提示: {}".format(note))
    if batch and template == "neb":
        tags = {"IMAGES": str(neb_images)}
        if not all(vasp.nonempty(image / "POSCAR") for image in vasp.image_directories(directory, tags, endpoints=True)):
            raise ValueError("NEB 图像未准备完成。")
    return "{} 准备完成: {}".format(directory, "、".join(items))


def _vasp_extra_outputs(sources, template, settings, neb_images):
    overrides = prep.vasp_overrides(template, settings, neb_images)
    for directory, source in sources.items():
        poscar = directory / "POSCAR"
        if template == "neb":
            can_interpolate = source is not None or all(prep.neb_endpoints(directory, settings))
            if source is not None:
                yield from (directory / name for name in prep.NEB_INPUTS)
            image_poscars = [image / "POSCAR" for image in vasp.image_directories(directory, overrides, endpoints=True)]
            if can_interpolate:
                yield from image_poscars
            if can_interpolate or all(path.is_file() for path in image_poscars):
                yield directory / "movie.xyz"
                yield directory / "movie"
        elif source is not None and source != poscar:
            yield poscar


def _vasp_files(settings, config_path, *, batch):
    template = _vasp_type()
    root = Path(".")
    neb_images = _neb_image_count(settings["neb"]["images"]) if template == "neb" else None
    if batch:
        sources = _batch_vasp_sources(root, settings, neb=template == "neb")
        if not sources:
            return 0
        _preview(list(sources))
    else:
        sources = {root: None if template == "neb" else prep.structure_source(root)}
    coarse = template == "coarse"
    ntasks = vasp.positive_int(settings["vasp_coarse"]["ntasks"] if coarse else settings["slurm"]["ntasks"])
    vtst = template in {"neb", "dimer"}
    solver = "vasp-batch" if batch else ("vasp-vtst" if vtst else ("vasp-coarse" if coarse else "vasp"))
    return _job_files(
        root, sources, "INCAR", partial(_prepare_vasp, template=template, settings=settings,
                                        ntasks=ntasks, neb_images=neb_images, sources=sources, batch=batch),
        settings, config_path, solver=solver, batch=batch, ntasks=ntasks, vtst=batch and vtst,
        coarse=batch and coarse,
        extra_outputs=_vasp_extra_outputs(sources, template, settings, neb_images),
    )


def _write_lobster(directory, force, *, settings, args):
    directory.mkdir(parents=True, exist_ok=True)
    lobster.initialize(directory, settings, Namespace(**vars(args), force=force),
                       allow_missing_structure=True)


def _lobster_files(settings, config_path, *, batch):
    root = Path(".")
    targets = [root]
    if batch:
        patterns = vasp.skip_patterns(vasp.WORKSPACE_SKIP) + vasp.skip_patterns(_skip_dirs(settings))
        targets = [path for path in sorted(root.iterdir())
                   if path.is_dir() and not vasp.ignored_directory(path, patterns)
                   and any((path / name).is_file() for name in ("WAVECAR", "POSCAR", "POTCAR"))]
        if not targets:
            print("当前目录下没有含 WAVECAR、POSCAR 或 POTCAR 的子目录。")
            return 0
        _preview(targets)
    energies = _ask("能量窗口（起止能量，空格分隔）", "-15 5").split()
    if len(energies) != 2:
        raise ValueError("请输入两个能量值，例如 -15 5。")
    pairs = _ask("积分原子对（如 1-2 3-4）", "", hint="自动").split()
    args = Namespace(start_energy=energies[0], end_energy=energies[1], pair=pairs,
                     basis_set=None, smearing_width=None, basis_function=[], cohp_generator=None)
    return _job_files(
        root, targets, "lobsterin", partial(_write_lobster, settings=settings["lobster"], args=args),
        settings, config_path, solver="lobster", batch=batch, ntasks=vasp.positive_int(settings["lobster"]["ntasks"]),
    )


def _vasp_status(settings, config_path):
    return vasp.status_report(["."], _skip_dirs(settings), Path("result.csv"))


def _lobster_summary(settings, config_path):
    return lobster.summary(Namespace(dirs=["."], csv=Path("icohp_summary.csv")), settings, allow_empty=True)


def _extract_contcars(settings, config_path):
    return vasp.extract_contcars(skip_dirs=_skip_dirs(settings))


TASKS = {
    "11": ("VASP 单个任务（当前目录）", partial(_vasp_files, batch=False)),
    "12": ("VASP 多任务批量（读取 ./Input/ 文件夹）", partial(_vasp_files, batch=True)),
    "21": ("LOBSTER 单个任务（当前目录）", partial(_lobster_files, batch=False)),
    "22": ("LOBSTER 多任务批量（当前目录子目录）", partial(_lobster_files, batch=True)),
    "31": ("VASP 结果汇总（输出表格 + ./result.csv）", _vasp_status),
    "32": ("LOBSTER / ICOHP 结果汇总（输出 ./icohp_summary.csv）", _lobster_summary),
    "33": ("提取已完成任务的 CONTCAR（保存到 ./CONTCARs/<子目录名>.vasp）", _extract_contcars),
}


def _error(error):
    print("ERROR: {}".format(error), file=sys.stderr)
    return 2


def _execute(code, config_path):
    try:
        settings = config.load_config(config_path)
        return TASKS[code][1](settings, config_path)
    except TASK_ERRORS as error:
        return _error(error)


def _interrupted():
    print("\n已中断", file=sys.stderr)
    return 130


def run_task(code, config_path=None):
    """Prompt for one task and return its exit status."""
    code = str(code).strip()
    if code not in TASKS:
        return _error("未知功能码 {!r}。可用功能码: {}".format(code, " / ".join(TASKS)))
    try:
        return _execute(code, config_path)
    except (EOFError, _MenuExit):
        print()
        return 0
    except KeyboardInterrupt:
        return _interrupted()


def _display(section):
    if section is None:
        print("========== VASP-BATCH v{} ==========".format(__version__))
        print("当前目录: {}\n".format(Path.cwd()))
        for number, title in SECTIONS.items():
            print("  {}) {}".format(number, title))
        print("  0) 退出")
        print("提示: 输入 1-3 进入子菜单，或直接输入功能码（如 11 / 12 / 31 / 33），q 退出")
    else:
        print("\n" + SECTIONS[section])
        for code, (title, _) in TASKS.items():
            if code.startswith(section):
                print("  {}) {}".format(code, title))
        print("  0) 返回主菜单")
        print("提示: 可直接输入任意功能码，q 退出")


def run_menu(config_path=None):
    """Run the numbered menu until a task finishes or the user exits."""
    section = None
    try:
        _display(section)
        while True:
            choice = _read().lower() or "0"
            if choice == "0":
                if section is None:
                    print()
                    return 0
                section = None
            elif choice in TASKS:
                return _execute(choice, config_path)
            elif section is None and choice in SECTIONS:
                section = choice
            else:
                print("无效选择，请输入菜单编号、两位功能码或 q。")
                continue
            _display(section)
    except TASK_ERRORS as error:
        return _error(error)
    except (EOFError, _MenuExit):
        print()
        return 0
    except KeyboardInterrupt:
        return _interrupted()
