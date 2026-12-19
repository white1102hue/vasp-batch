"""User configuration and atomic workspace writes."""

import configparser
import csv
import os
import shutil
import stat
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from uuid import uuid4


GENERATION_SECTIONS = ("tools", "kpoints", "potcar", "fix_atoms", "magnetism", "neb", "vasp_gen")


DEFAULTS = {
    "slurm": {
        "nodes": "1",
        "ntasks": "28",
        "cpus_per_task": "1",
        "partition": "normal,normal1,normal2,normal3,normal4",
        "time": "",
        "output": "%j.out",
        "error": "%j.err",
        "sbatch": "sbatch",
        "mpi_cmd": "mpirun",
    },
    "vasp": {
        "intel_setvars": "/data/app/intel2022.3.1/setvars.sh",
        "bin_dir": "/data/app/vasp.6.1.0/bin",
        "modules": "",
        "command": "vasp_std",
        "skip_dirs": "input,contcars,dist,tmp*,temp,temp_*,*.tmp",
        "restart_endpoints": "no",
        "allow_local": "no",
        "fail_on_unconverged": "yes",
        "use_machinefile": "no",
        "machinefile_flag": "-f",
    },
    "vasp_vtst": {
        "intel_setvars": "",
        "bin_dir": "",
        "modules": "intel/2020u4 vasp/vtst/6.1.0",
        "command": "vasp_std",
    },
    "vasp_coarse": {
        "nodes": "1",
        "ntasks": "28",
        "cpus_per_task": "1",
        "partition": "n28-5120",
        "output": "%J.stdout",
        "error": "%J.stderr",
        "intel_setvars": "",
        "bin_dir": "/apps/vasp/5.4.1",
        "modules": "openmpi/1.8.8-intel2015u3",
        "command": "vasp_std",
        "use_machinefile": "yes",
        "machinefile_flag": "-machinefile",
    },
    "lobster": {
        "command": "lobster",
        "ntasks": "1",
        "cpus_per_task": "28",
        "time": "24:00:00",
        "cohp_start_energy": "-15",
        "cohp_end_energy": "5",
        "basis_set": "pbeVaspFit2015",
        "gaussian_smearing_width": "0.1",
        "cohp_generator": "from 0.1 to 3.5 orbitalwise",
    },
    "cp2k": {
        "modules": "gcc/10.2.0",
        "gcc_lib_dir": "/data/app/gcc10.2.0/lib64",
        "intel_setvars": "/data/soft/intel/oneapi2022/setvars.sh",
        "root": "/data/app/cp2k-oneapi/cp2k-2023.2",
        "command": "cp2k.psmp",
    },
    "gaussian": {"command": "", "root": ""},
    "gromacs": {
        "modules": "gcc/13.2.0 openmpi/4.1.6-gcc13.2.0",
        "gmxrc": "$HOME/software/GROMACS-2026.4/install/bin/GMXRC",
        "command": "gmx_mpi",
        "deffnm": "md",
        "check_avx512": "yes",
    },
    "lammps": {
        "modules": "gcc/13.2.0 openmpi/4.1.6-gcc13.2.0",
        "root": "$HOME/software/LAMMPS-22Jul2025_update6",
        "command": "",
        "conda_sh": "$HOME/miniconda3/etc/profile.d/conda.sh",
        "conda_env": "ase",
        "input": "in.lammps",
    },
    "raspa": {
        "setup": "$HOME/software/RASPA2/load_raspa2.sh",
        "root": "",
        "command": "",
        "ntasks": "1",
        "input": "simulation.input",
    },
    "tools": {"vaspkit": "vaspkit", "nebmake": "nebmake.pl"},
    "kpoints": {
        "enabled": "yes", "scheme": "2", "kspacing": "0.035", "dos_kspacing": "0.035",
        "coarse_kspacing": "0.06", "gamma_only": "no",
    },
    "potcar": {"enabled": "yes"},
    "fix_atoms": {
        "enabled": "yes",
        "mode": "layers",
        "bottom_layers": "2",
        "layer_tol": "0.5",
        "z_min": "0.0",
        "z_max": "0.5",
        "height_coord": "fractional",
        "freq_mode": "elements",
        "freq_free_elements": "H,C,N,O,S",
        "apply_types": "opt,coarse,freq,dimer,neb",
        "custom_stdin": "",
    },
    "magnetism": {
        "enabled": "yes",
        "magnetic_elements": "V,Cr,Mn,Fe,Co,Ni,Mo,Rh,W,Re,Os,Ir,Ce,Pr,Nd,Pm,Sm,Eu,Gd,Tb,Dy,Ho,Er,Tm,Yb,U",
        "element_magmom": ("V:3,Cr:5,Mn:5,Fe:4,Co:3,Ni:2,Mo:1,Ru:0,Rh:1,W:1,Re:1,Os:1,Ir:1,"
                           "Ce:1,Pr:2,Nd:3,Sm:5,Eu:6,Gd:7,Tb:6,Dy:5,Ho:4,Er:3,Tm:2,Yb:1,U:3"),
        "default_magmom": "3",
        "nonmagnetic_magmom": "0",
        "set_magmom": "yes",
    },
    "neb": {
        "images": "4", "method": "vaspkit", "initial_poscar": "POSCAR_IS",
        "final_poscar": "POSCAR_FS", "spring": "-5", "lclimb": ".TRUE.", "custom_stdin": "",
    },
    "vasp_gen": {"incar_overrides": "ISPIN=2"},
}


CONFIG_HEADER = "# 默认配置。字面百分号可写成 %%，例如 Slurm 的 %%j。"
CONFIG_COMMENTS = {
    "slurm": (
        "Slurm 作业提交和 MPI 参数。",
        "节点数。", "MPI 进程总数。", "每个 MPI 进程的 CPU 数。", "分区，多个分区用逗号分隔。",
        "最长运行时间，留空使用集群默认值。", "标准输出文件名。", "标准错误文件名。",
        "sbatch 命令或路径。", "MPI 启动命令，本地单进程可填 direct。",
    ),
    "vasp": (
        "标准 VASP 运行设置。",
        "Intel 环境初始化脚本。", "VASP 可执行文件目录。", "环境模块，用空格分隔。",
        "VASP 命令或路径。", "批量扫描时忽略的目录名模式。", "续算时是否更新 NEB 端点。",
        "是否允许在 Slurm 外运行。", "未收敛时是否返回非零退出码。",
        "Slurm 下是否用 srun 生成 nodefile 并传给 mpirun。",
        "mpirun 指定 nodefile 的参数（Intel MPI 用 -f，OpenMPI 用 -machinefile）。",
    ),
    "vasp_vtst": (
        "带 VTST 的 VASP，用于 NEB 和 Dimer。",
        "Intel 环境初始化脚本。", "VASP 可执行文件目录。", "环境模块，用空格分隔。", "VASP 命令或路径。",
    ),
    "vasp_coarse": (
        "粗优化专用 VASP 5.4.1 运行设置。",
        "节点数。", "MPI 进程总数。", "每个 MPI 进程的 CPU 数。", "分区，多个分区用逗号分隔。",
        "标准输出文件名。", "标准错误文件名。", "Intel 环境初始化脚本。",
        "VASP 可执行文件目录。", "环境模块，用空格分隔。", "VASP 命令或路径。",
        "Slurm 下是否用 srun 生成 nodefile 并传给 mpirun -machinefile。",
        "mpirun 指定 nodefile 的参数（OpenMPI 1.8.8 用 -machinefile）。",
    ),
    "lobster": (
        "LOBSTER 运行和 lobsterin 参数。",
        "LOBSTER 命令或路径。", "MPI 进程数。", "每个进程的 CPU 数。", "最长运行时间。",
        "COHP 能量窗口下限（eV）。", "COHP 能量窗口上限（eV）。", "投影基组。",
        "高斯展宽（eV）。", "自动选择 COHP 原子对的表达式。",
    ),
    "cp2k": (
        "CP2K 运行设置。",
        "环境模块，用空格分隔。", "GCC 动态库目录。", "Intel 环境初始化脚本。", "CP2K 安装目录。", "CP2K 命令或路径。",
    ),
    "gaussian": (
        "Gaussian 运行设置。",
        "Gaussian 命令或路径，留空自动查找 g16 或 g09。", "Gaussian 安装根目录。",
    ),
    "gromacs": (
        "GROMACS 运行设置。",
        "环境模块，用空格分隔。", "GMXRC 环境脚本。", "GROMACS 命令或路径。",
        "默认输入文件前缀。", "是否检查 CPU 的 AVX-512 支持。",
    ),
    "lammps": (
        "LAMMPS 运行设置。",
        "环境模块，用空格分隔。", "LAMMPS 安装根目录。", "LAMMPS 命令或路径，留空查找 lmp_mpi。",
        "Conda 初始化脚本。", "Conda 环境名。", "默认输入文件。",
    ),
    "raspa": (
        "RASPA2 运行设置。",
        "RASPA2 环境初始化脚本。", "RASPA2 安装根目录。", "RASPA2 命令或路径，留空查找 simulate。",
        "MPI 进程数。", "默认输入文件。",
    ),
    "tools": (
        "外部输入文件准备工具。可用 PATH 中的命令名或指定路径。",
        "VASPKIT 命令或路径。", "VTST nebmake.pl 命令或路径。",
    ),
    "kpoints": (
        "调用 VASPKIT 102 生成 KPOINTS。INCAR 中的正值 KSPACING 优先。",
        "是否生成 KPOINTS。",
        "网格类型：1 为 Monkhorst-Pack，2 为 Gamma 中心。", "常规网格间距，单位为 2π/Å。",
        "DOS 和 ICOHP 网格间距，单位为 2π/Å。", "粗优化网格间距，单位为 2π/Å，填 0 表示仅用 Gamma 点。",
        "是否向 VASPKIT 传入间距 0，只用 Gamma 点。",
    ),
    "potcar": (
        "调用 VASPKIT 103 按 POSCAR 元素顺序准备 POTCAR。",
        "是否生成 POTCAR。赝势库由 VASPKIT 配置。",
    ),
    "fix_atoms": (
        "频率计算默认按元素固定，其他计算调用 VASPKIT 402 按底部层数或 z 高度范围固定。",
        "是否固定原子。",
        "固定方式：layers 按层，heights 按高度范围。",
        "要固定的底部层数。",
        "按层固定的容差（Å），VASPKIT 1.4+ 自动换算为分数坐标。",
        "按高度固定的 z 下限。",
        "按高度固定的 z 上限。",
        "高度坐标类型：fractional 为分数坐标，cartesian 为笛卡尔坐标（Å）。",
        "频率固定方式：elements 按元素固定，vaspkit 调用 VASPKIT 402。",
        "频率计算中保持自由的元素，逗号或空白分隔，不区分大小写。其余元素全部固定。",
        "启用固定的计算类型，逗号分隔。",
        "自定义标准输入，分号分行。支持 {poscar}、{layer_tol}、{bottom_layers}、{z_min}、{z_max}。",
    ),
    "magnetism": (
        "根据 POSCAR 的元素自动设置 ISPIN 和 MAGMOM。",
        "是否启用自动自旋设置。",
        "启用自旋极化的元素，逗号分隔，元素名不区分大小写。",
        "各磁性元素的初始磁矩（μB），格式为 元素:磁矩，逗号分隔。",
        "未单独指定磁矩的磁性元素的初始磁矩（μB）。",
        "自旋极化计算中非磁性元素的初始磁矩（μB）。",
        "ISPIN = 2 时是否写入 MAGMOM。",
    ),
    "neb": (
        "调用外部工具生成 NEB 图像，并设置 INCAR。",
        "中间图像数，不含端点。", "插值方式：vaspkit（任务 505）或 nebmake。", "初始结构路径，相对于任务目录。",
        "终止结构路径，相对于任务目录。", "INCAR 的 SPRING。", "INCAR 的 LCLIMB（.TRUE. 或 .FALSE.）。",
        "自定义 VASPKIT 标准输入，分号分行。支持 {initial}、{final}、{images}。",
    ),
    "vasp_gen": (
        "菜单生成 VASP 输入文件时使用的全局 INCAR 设置。",
        "用分号分隔 KEY=VALUE，例如 ENCUT=520; EDIFF=1E-6。NEB 专用参数优先。",
    ),
}


def local_config_path():
    return Path.cwd() / "vasp-batch.ini"


def config_path(override=None):
    path = override or os.environ.get("VASP_BATCH_CONFIG")
    if path:
        return Path(path).expanduser()
    local = local_config_path()
    return local if local.is_file() else Path.home() / ".config/vasp-batch/config.ini"


def config_parser():
    return configparser.ConfigParser(interpolation=None)


def load_config(path=None):
    config = config_parser()
    config.read_dict(DEFAULTS)
    path = config_path(path)
    try:
        with path.open(encoding="utf-8") as stream:
            contents = stream.read()
        if contents.startswith(CONFIG_HEADER + "\n"):
            contents = contents.replace("%%", "%")
        config.read_string(contents, source=str(path))
    except FileNotFoundError:
        pass
    return config


def default_config_text():
    lines = [CONFIG_HEADER]
    runtime_sections = [section for section in DEFAULTS if section not in GENERATION_SECTIONS]
    for section in (*runtime_sections, *GENERATION_SECTIONS):
        description, *comments = CONFIG_COMMENTS[section]
        lines.extend(("", "# " + description, "[" + section + "]"))
        for (key, value), comment in zip(DEFAULTS[section].items(), comments):
            lines.extend(("# " + comment, "{} = {}".format(key, value.replace("%", "%%")).rstrip()))
    return "\n".join(lines) + "\n"


def atomic_write(path, contents, *, mode=None, overwrite=True):
    """Publish a complete LF file. A no-clobber publish also handles racing writers."""
    path = Path(path)
    if mode is None and path.exists():
        mode = stat.S_IMODE(path.stat().st_mode)
    fd, name = tempfile.mkstemp(prefix="." + path.name + ".", dir=str(path.parent))
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        if mode is not None:
            temporary.chmod(mode)
        if overwrite:
            os.replace(str(temporary), str(path))
        else:
            os.link(str(temporary), str(path))
    finally:
        temporary.unlink(missing_ok=True)


def lf_bytes(contents):
    contents = contents.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return contents if contents.endswith(b"\n") else contents + b"\n"


def atomic_text(path, text, **kwargs):
    atomic_write(path, lf_bytes(text.encode("utf-8")), **kwargs)


def write_csv(path, header, rows):
    stream = StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    atomic_text(path, stream.getvalue())


@contextmanager
def file_lock(path):
    """Serialize mutations through a stable lock file, released on process exit."""
    with Path(path).open("a+b") as stream:
        if os.name == "nt":
            import msvcrt

            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise ValueError("Another process has locked {}".format(path)) from error
        else:
            import fcntl

            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ValueError("Another process has locked {}".format(path)) from error
        yield


def run_id():
    return "{}_{}".format(datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S"), uuid4().hex)


def backup(path, identifier):
    path = Path(path)
    shutil.copy2(str(path), str(path.with_name(path.name + ".before_" + identifier)))


def init_config(path=None, force=False):
    path = config_path(path)
    if path.exists() and not force:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        atomic_text(path, default_config_text(), overwrite=force)
    except FileExistsError:
        return False
    return True


def set_config(section, key, value, path=None):
    if section not in DEFAULTS or key not in DEFAULTS[section]:
        raise ValueError("Unknown configuration setting [{}] {}".format(section, key))
    if "\n" in value or "\r" in value:
        raise ValueError("Configuration values must fit on one line")
    path = config_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path.with_name("." + path.name + ".lock")):
        config = load_config(path)
        config[section][key] = value
        stream = StringIO()
        config.write(stream)
        atomic_text(path, stream.getvalue())
