"""Prepare VASP inputs and run external tools when needed."""

import logging
import math
import os
import re
import shutil
import subprocess
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from . import incar, vasp
from .config import DEFAULTS, atomic_text, atomic_write, lf_bytes


TOOL_ERRORS = (OSError, ValueError, subprocess.SubprocessError)
NEB_INITIAL = ("POSCAR_IS", "IS/POSCAR", "initial/POSCAR")
NEB_FINAL = ("POSCAR_FS", "FS/POSCAR", "final/POSCAR")
NEB_INPUTS = ("ini.vasp", "fin.vasp")
STRUCTURE_EXTENSIONS = (".vasp", ".cif")
_NEB_INITIAL_RE = re.compile(r"^(?:(?:is|ini|initial)(?:[_\-\s.].*)?|.+[_\-\s.](?:is|ini|initial))$", re.I)
_NEB_FINAL_RE = re.compile(r"^(?:(?:fs|fin|final)(?:[_\-\s.].*)?|.+[_\-\s.](?:fs|fin|final))$", re.I)
FIX_OUTPUTS = ("POSCAR_FIX", "POSCAR_FIX.vasp")
SELECTIVE_NOTE = "POSCAR 已有固定（Selective dynamics），非频率计算跳过重新固定"


@dataclass
class Preparation:
    created: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    fixed: list = field(default_factory=list)
    images: list = field(default_factory=list)

    def add(self, result):
        existing = set(self.created)
        self.created.extend(path for path in result.created if path not in existing)
        self.notes.extend(result.notes)
        self.fixed.extend(result.fixed)
        self.images.extend(result.images)


def _choice(cfg, key, options):
    value = cfg[key].strip().lower()
    if value not in options:
        raise ValueError("{} must be one of {} (got {!r})".format(key, ", ".join(options), value))
    return value


def tool_command(settings, key):
    """Resolve a configured executable before changing the subprocess cwd."""
    value = settings["tools"][key].strip()
    if value.startswith("~"):
        value = str(Path(value).expanduser())
    return vasp.command_args(value, os.environ)


def _require_tool(settings, key, name):
    try:
        return tool_command(settings, key)
    except (OSError, ValueError) as error:
        raise ValueError("{} unavailable ({})".format(name, error)) from error


def _run(command, directory, *, input_text=""):
    try:
        subprocess.run(command, cwd=directory, input=input_text.encode("utf-8"), stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, check=True, timeout=120)
    except subprocess.CalledProcessError as error:
        lines = (error.stdout or b"").decode("utf-8", errors="replace").strip().splitlines()
        detail = ": " + "\n".join(lines[-5:]) if lines else ""
        raise ValueError("{} exited with status {}{}".format(command[0], error.returncode, detail)) from error


def _file_state(path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _check_output(path, previous, tool):
    if not vasp.nonempty(path) or _file_state(path) == previous:
        raise ValueError("{} did not write {}".format(tool, path))


def _normalize_output(path):
    original = path.read_bytes()
    normalized = lf_bytes(original)
    if normalized != original:
        atomic_write(path, normalized)
    return normalized


@contextmanager
def _vaspkit_staging(directory):
    scratch = directory.resolve() / (".vaspkit-" + uuid4().hex)
    scratch.mkdir()
    try:
        yield scratch
    finally:
        if scratch.resolve() != scratch:
            raise ValueError("VASPKIT staging path changed: {}".format(scratch))
        shutil.rmtree(scratch)


def structure_source(directory):
    """Choose the POSCAR or the sole structure in the preferred format."""
    directory = Path(directory)
    poscar = directory / "POSCAR"
    if poscar.is_file():
        return poscar
    if not directory.is_dir():
        return None
    candidates = sorted(path for path in directory.iterdir() if path.is_file())
    for extension in STRUCTURE_EXTENSIONS:
        matches = [path for path in candidates if path.suffix.lower() == extension]
        if len(matches) > 1:
            raise ValueError("{} 中有多个 {} 结构文件：{}。请保留一个结构文件或使用 Input/ 批量模式。"
                             .format(directory, extension, "、".join(path.name for path in matches)))
        if matches:
            return matches[0]
    return None


@contextmanager
def _convert_cif(source, directory, settings):
    command = _require_tool(settings, "vaspkit", "VASPKIT")
    with _vaspkit_staging(directory) as scratch:
        # A simple local filename avoids VASPKIT filename parsing and encoding issues.
        atomic_write(scratch / "structure.cif", lf_bytes(source.read_bytes()))
        _run(command, scratch, input_text="105\nstructure.cif\n\n")
        generated = scratch / "POSCAR"
        _check_output(generated, None, "VASPKIT task 105")
        yield generated


def _structure_bytes(source, directory, settings):
    if source.suffix.lower() != ".cif":
        return lf_bytes(source.read_bytes())
    with _convert_cif(source, directory, settings) as generated:
        return lf_bytes(generated.read_bytes())


def resolve_structure_to_poscar(directory, settings, *, source=None, force=False):
    """Resolve a structure to POSCAR, keeping an existing target unless forced."""
    directory = Path(directory)
    target = directory / "POSCAR"
    if source is None:
        source = structure_source(directory)
        if source is None:
            raise ValueError("{} 中找不到 POSCAR、.vasp 或 .cif 结构文件。".format(directory))
    source = Path(source)
    if source.name.upper() != "POSCAR" and source.suffix.lower() not in STRUCTURE_EXTENSIONS:
        raise ValueError("不支持的结构文件：{}。请选择 POSCAR、.vasp 或 .cif。".format(source))
    if not source.is_file():
        raise ValueError("结构文件不存在：{}".format(source))
    if target.resolve() == source.resolve() or (target.is_file() and not force):
        return target
    directory.mkdir(parents=True, exist_ok=True)
    atomic_write(target, _structure_bytes(source, directory, settings), overwrite=force)
    return target


def _vaspkit_generate(directory, poscar, settings, input_text, name):
    try:
        command = _require_tool(settings, "vaspkit", "VASPKIT")
    except ValueError as error:
        return Preparation(notes=["{} skipped: {}".format(name, error)])

    output = directory / name
    try:
        with _vaspkit_staging(directory) as scratch:
            # Task 102 can also write POTCAR. Publish only the requested file.
            atomic_write(scratch / "POSCAR", lf_bytes(poscar.read_bytes()))
            _run(command, scratch, input_text=input_text)
            generated = scratch / name
            _check_output(generated, None, "VASPKIT")
            atomic_write(output, lf_bytes(generated.read_bytes()))
    except TOOL_ERRORS as error:
        return Preparation(notes=["{} generation failed: {}".format(name, error)])
    return Preparation(created=[output])


def generate_kpoints(directory, calc_type, settings, *, incar_tags=None, poscar_path=None):
    """Run VASPKIT task 102 for the configured mesh."""
    cfg = settings["kpoints"]
    if not cfg.getboolean("enabled") or incar.has_kspacing(incar_tags or {}):
        return Preparation()

    scheme = _choice(cfg, "scheme", ("1", "2"))
    if cfg.getboolean("gamma_only"):
        spacing = "0"
    elif calc_type == "coarse":
        raw = incar.real(cfg.get("coarse_kspacing", "0.06"))
        if raw < 0:
            raise ValueError("KPOINTS spacing must be non-negative")
        spacing = "0" if raw == 0 else raw
    else:
        spacing = incar.real(cfg["dos_kspacing" if calc_type in {"dos", "icohp"} else "kspacing"])
        if spacing <= 0:
            raise ValueError("KPOINTS spacing must be positive")
    directory = Path(directory)
    poscar = Path(poscar_path) if poscar_path is not None else directory / "POSCAR"
    return _vaspkit_generate(directory, poscar, settings, "102\n{}\n{}\n".format(scheme, spacing), "KPOINTS")


def generate_potcar(directory, settings, *, poscar_path=None):
    """Run VASPKIT task 103 for the POSCAR element order."""
    if not settings["potcar"].getboolean("enabled"):
        return Preparation()
    directory = Path(directory)
    poscar = Path(poscar_path) if poscar_path is not None else directory / "POSCAR"
    return _vaspkit_generate(directory, poscar, settings, "103\n", "POTCAR")


def _custom_input(template, **values):
    try:
        return "\n".join(line.strip().format(**values) for line in template.split(";")) + "\n"
    except (KeyError, IndexError, AttributeError, ValueError) as error:
        raise ValueError("Invalid custom_stdin: {}".format(error)) from error


def _is_selective_dynamics(line):
    fields = re.split(r"[#!]", line, maxsplit=1)[0].lower().split()
    return fields in (["s"], ["selective", "dynamics"])


def has_selective_dynamics(poscar_path):
    """Recognize the VASP 4 or VASP 5 selective dynamics header."""
    with Path(poscar_path).open(encoding="utf-8", errors="replace") as stream:
        for number, line in enumerate(stream, 1):
            if number in (7, 8) and _is_selective_dynamics(line):
                return True
            if number == 8:
                break
    return False


def _poscar_c_length(poscar_path):
    """Return the scaled length of the POSCAR c vector in angstroms."""
    with Path(poscar_path).open(encoding="utf-8", errors="replace") as stream:
        lines = [stream.readline() for _ in range(5)]
    try:
        _, _, c = vasp.parse_poscar_lattice(lines)
        length = math.hypot(*c)
        if length <= 0 or not math.isfinite(length):
            raise ValueError("Invalid c vector length")
        return length
    except ValueError as error:
        raise ValueError("Invalid POSCAR scale or lattice vectors in {}".format(poscar_path)) from error


@dataclass
class _FixModes:
    has_menu: bool = False
    layers_num: str = ""
    heights_num: str = ""
    legacy_13: bool = False


def _probe_fix_modes(command, directory, selection):
    """Read the task 402 menu before choosing a version-specific prompt sequence."""
    try:
        result = subprocess.run(command, cwd=directory, input=("402\n" + selection + "0\n").encode("utf-8"),
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)
        stdout = result.stdout
    except subprocess.TimeoutExpired as error:
        stdout = error.stdout
    output = (stdout or b"").decode("utf-8", errors="replace")
    version = re.search(r"\bVASPKIT\s+(?:(?:Standard|Pro)\s+)?Edition\s+(\d+)\.(\d+)", output, re.I)
    legacy_13 = version is not None and tuple(map(int, version.groups())) < (1, 4)
    sections = re.split(r"\bFixed Modes\b", output, flags=re.I)
    if len(sections) == 1:
        return _FixModes(legacy_13=legacy_13)
    menu = re.split(r"^\s*0\)\s*Quit\b|--->>", sections[-1], maxsplit=1, flags=re.I | re.M)[0]
    modes = _FixModes(has_menu=True, legacy_13=legacy_13)
    for number, label in re.findall(r"^\s*(\d+)\)\s*(.+?)\s*$", menu, re.M):
        label = label.lower()
        if "by layers" in label:
            modes.layers_num = number
        elif "by heights" in label:
            modes.heights_num = number
        else:
            continue
        modes.legacy_13 |= "(fff)" in label
    return modes


def fix_atoms_by_elements(poscar_path, free_elements):
    """Replace dynamics flags by element and return the updated path and summary."""
    path = Path(poscar_path)
    text = path.read_text(encoding="utf-8")
    geometry, _, _ = vasp.parse_poscar(text)
    if not geometry.species:
        raise ValueError("VASP 4 POSCAR has no element names; cannot fix atoms by element")

    symbols = [token for token in re.split(r"[\s,]+", free_elements) if token]
    free_set = {symbol.lower() for symbol in symbols}
    lines = text.splitlines()
    mode_index = 7  # The species and counts are on lines 6 and 7.
    if _is_selective_dynamics(lines[mode_index]):
        mode_index += 1
    updated = [*lines[:7], "Selective dynamics", lines[mode_index]]
    start = mode_index + 1
    fixed_symbols = {}
    free_symbols = {}
    fixed_count = 0
    for element, count in zip(geometry.species, geometry.counts):
        symbol = element.lower()
        if symbol in free_set:
            free_symbols.setdefault(symbol, element)
            flags = "T T T"
        else:
            fixed_symbols.setdefault(symbol, element)
            fixed_count += count
            flags = "F F F"
        end = start + count
        for line in lines[start:end]:
            coordinates = re.split(r"[#!]", line, maxsplit=1)[0].split()[:3]
            updated.append(" ".join(coordinates) + " " + flags)
        start = end
    atomic_text(path, "\n".join(updated) + "\n")

    free_count = sum(geometry.counts) - fixed_count
    fixed_names = ", ".join(fixed_symbols.values())
    free_names = ", ".join(free_symbols.values())
    if fixed_count == 0:
        note = "频率固定: 全部 {} 个原子均为自由元素（{}），已全部设为 T T T".format(free_count, free_names)
    elif free_count == 0:
        note = "频率固定: 未检测到自由元素（{}），已固定全部 {} 个基底原子".format(
            ", ".join(symbols) or "无", fixed_count)
    else:
        note = "频率固定: 已固定基底 {} 个原子（{}），放开吸附物 {} 个原子（{}）".format(
            fixed_count, fixed_names, free_count, free_names)
    return path, note


def fix_atoms(directory, fix_cfg, *, poscar_path=None, calc_type=None, notes=None):
    """Return the updated POSCAR path, or None if fixing was skipped."""
    directory = Path(directory)
    path = Path(poscar_path) if poscar_path is not None else directory / "POSCAR"
    if calc_type not in (None, "freq") and has_selective_dynamics(path):
        print(SELECTIVE_NOTE)
        return None
    if "fix_atoms" in fix_cfg:
        settings, cfg = fix_cfg, fix_cfg["fix_atoms"]
    else:
        settings = getattr(fix_cfg, "parser", DEFAULTS)
        cfg = fix_cfg
    cfg = {**DEFAULTS["fix_atoms"], **cfg}
    custom = cfg["custom_stdin"].strip()
    if calc_type == "freq" and not custom and _choice(cfg, "freq_mode", ("elements", "vaspkit")) == "elements":
        path, note = fix_atoms_by_elements(path, cfg["freq_free_elements"])
        if notes is None:
            print(note)
        else:
            notes.append(note)
        return path

    command = _require_tool(settings, "vaspkit", "VASPKIT")
    resolved = path.resolve()
    with _vaspkit_staging(directory) as scratch:
        staged_poscar = scratch / "POSCAR"
        atomic_write(staged_poscar, lf_bytes(path.read_bytes()))
        if custom:
            input_text = _custom_input(custom, poscar=resolved, layer_tol=cfg["layer_tol"],
                                       bottom_layers=cfg["bottom_layers"], z_min=cfg["z_min"], z_max=cfg["z_max"])
        else:
            mode = _choice(cfg, "mode", ("layers", "heights"))
            selection = "1\n"
            probe = _probe_fix_modes(command, scratch, selection)
            if mode == "layers":
                tolerance = incar.real(cfg["layer_tol"])
                if tolerance < 0:
                    raise ValueError("layer_tol must be non-negative")
                layers = vasp.positive_int(cfg["bottom_layers"])
                if not probe.has_menu:
                    input_text = "402\n{}{:.15g}\n{}\n".format(selection, tolerance, layers)
                elif probe.legacy_13:
                    mode_num = probe.layers_num or "1"
                    input_text = "402\n{}{}\n{:.15g}\n{}\n1-3\n".format(selection, mode_num, tolerance, layers)
                else:
                    mode_num = probe.layers_num or "2"
                    frac_tol = tolerance / _poscar_c_length(staged_poscar)
                    layer_spec = "1" if layers == 1 else "1-{}".format(layers)
                    input_text = "402\n{}{}\n{:.15g}\n{}\n1-3\n".format(selection, mode_num, frac_tol, layer_spec)
            else:
                z_min = incar.real(cfg["z_min"])
                z_max = incar.real(cfg["z_max"])
                if z_min >= z_max:
                    raise ValueError("z_min must be less than z_max")
                coord = _choice(cfg, "height_coord", ("fractional", "cartesian"))
                coord_code = "1" if coord == "fractional" else "2"
                if not probe.has_menu or probe.legacy_13:
                    mode_num = probe.heights_num or "2"
                else:
                    mode_num = probe.heights_num or "3"
                input_text = "402\n{}{}\n{:.15g} {:.15g}\n{}\n1-3\n".format(
                    selection, mode_num, z_min, z_max, coord_code)

        candidates = tuple(scratch / name for name in FIX_OUTPUTS)
        _run(command, scratch, input_text=input_text)
        output = next((candidate for candidate in candidates if vasp.nonempty(candidate)), None)
        if output is None:
            raise ValueError("VASPKIT task 402 did not write {}".format(" or ".join(str(c) for c in candidates)))
        fixed = _normalize_output(output)
    atomic_write(path, fixed)
    return path


def neb_endpoints(directory, settings):
    """Return the first available path for each endpoint, or None."""
    directory = Path(directory)
    cfg = settings["neb"]

    files = {}
    scanned = []
    if directory.is_dir():
        for path in sorted(directory.iterdir()):
            if path.is_file():
                files.setdefault(path.name.lower(), path)
                if not path.name.startswith("."):
                    scanned.append(path)

    def locate_fallback(pattern, other_pattern, label, preferred):
        groups = {".vasp": [], ".cif": [], "": []}
        for path in scanned:
            suffix = path.suffix.lower()
            if suffix in STRUCTURE_EXTENSIONS:
                stem = path.stem
            elif suffix == "":
                suffix = ""
                stem = path.name
            else:
                continue
            if pattern.match(stem) and not other_pattern.match(stem):
                groups[suffix].append(path)
        for ext in (".vasp", ".cif", ""):
            matches = groups[ext]
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                raise ValueError(
                    "{} 中有多个 NEB {}结构文件：{}。请只保留一个或改名为 {}。"
                    .format(directory, label, "、".join(p.name for p in matches), preferred)
                )
        return None

    def locate(stem, key, defaults, pattern, other_pattern, label, preferred):
        for name in (stem + ".vasp", stem + ".cif", stem):
            if name in files:
                return files[name]
        paths = (directory / name for name in (cfg[key], *defaults) if name)
        exact = next((path for path in paths if path.is_file()), None)
        if exact is not None:
            return exact
        return locate_fallback(pattern, other_pattern, label, preferred)

    return (
        locate("ini", "initial_poscar", NEB_INITIAL, _NEB_INITIAL_RE, _NEB_FINAL_RE, "初态", "ini.vasp / POSCAR_IS"),
        locate("fin", "final_poscar", NEB_FINAL, _NEB_FINAL_RE, _NEB_INITIAL_RE, "末态", "fin.vasp / POSCAR_FS"),
    )


def copy_neb_endpoints(directory, settings, endpoints, *, force=False):
    """Prepare job-local VASP endpoints from a batch source."""
    paths = tuple(directory / name for name in NEB_INPUTS)
    pending = [(path, _structure_bytes(source, directory, settings))
               for source, path in zip(endpoints, paths) if force or not path.is_file()]
    for path, data in pending:
        atomic_write(path, data, overwrite=force)
    return Preparation(created=[path for path, _ in pending])


def _neb_overrides(cfg, images):
    spring = cfg["spring"].strip()
    incar.real(spring)
    climb = cfg["lclimb"].strip().strip(".").lower()
    if climb not in {"t", "true", "yes", "1", "f", "false", "no", "0"}:
        raise ValueError("lclimb must be a boolean")
    return {"IMAGES": str(images), "SPRING": spring,
            "LCLIMB": ".TRUE." if climb in {"t", "true", "yes", "1"} else ".FALSE."}


def _assignments(tags):
    return ["{}={}".format(key, value) for key, value in tags.items()]


def _interpolate(directory, settings, images, initial, final):
    cfg = settings["neb"]
    method = _choice(cfg, "method", ("vaspkit", "nebmake"))
    name = "VASPKIT" if method == "vaspkit" else "nebmake.pl"
    command = _require_tool(settings, method, name)
    custom = cfg["custom_stdin"].strip() if method == "vaspkit" else ""
    root = directory.resolve() if method == "vaspkit" and not custom else None
    with ExitStack() as stack:
        scratch = None
        args = []
        for index, path in enumerate((initial, final)):
            resolved = path.resolve()
            try:
                arg = str(resolved) if root is None else resolved.relative_to(root).as_posix()
            except ValueError:
                arg = None
            if path.suffix.lower() == ".cif" or arg is None or (root is not None and any(ch.isspace() for ch in arg)):
                if scratch is None:
                    scratch = stack.enter_context(_vaspkit_staging(directory))
                staged = scratch / NEB_INPUTS[index]
                atomic_write(staged, _structure_bytes(path, directory, settings))
                arg = str(staged) if root is None else "{}/{}".format(scratch.name, staged.name)
            args.append(arg)
        arg_initial, arg_final = args
        if method == "nebmake":
            _run(command + [arg_initial, arg_final, str(images)], directory)
        else:
            if custom:
                input_text = _custom_input(custom, initial=arg_initial, final=arg_final, images=images)
            else:
                # Task 505 requires unquoted, whitespace-free filenames on one line.
                input_text = "505\n{} {} {}\n".format(arg_initial, arg_final, images)
            _run(command, directory, input_text=input_text)
    return name


def _generate_images(directory, settings, images, force, endpoints=None):
    if (directory / "01/POSCAR").is_file() and not force:
        return Preparation()
    initial, final = neb_endpoints(directory, settings) if endpoints is None else endpoints
    if initial is None or final is None:
        return Preparation()
    tags = {"IMAGES": str(images)}
    paths = [image / "POSCAR" for image in vasp.image_directories(directory, tags, endpoints=True)]
    previous = [_file_state(path) for path in paths]
    if not force and any(state is not None for state in previous):
        return Preparation(notes=["NEB interpolation skipped: existing images require overwrite approval"])

    saved = [path.read_bytes() if state is not None else None for path, state in zip(paths, previous)]
    try:
        name = _interpolate(directory, settings, images, initial, final)
        for path, state in zip(paths, previous):
            _check_output(path, state, name)
        for path in paths:
            _normalize_output(path)
    except TOOL_ERRORS:
        for path, state, original in zip(paths, previous, saved):
            if state is None and path.is_file():
                path.unlink(missing_ok=True)
            elif state is not None and _file_state(path) != state:
                atomic_write(path, original)
        raise
    return Preparation(created=list(paths), images=paths)


def write_neb_movie(directory, image_poscars, *, notes=None, overwrite=True):
    """Write an extended XYZ movie from ordered POSCARs, or report why it was skipped."""
    movie_path = Path(directory) / "movie.xyz"
    lines = []
    first_geometry = first_lattice = None
    try:
        for path in map(Path, image_poscars):
            image = path.parent.name
            label = "{}/{}".format(image, path.name)
            try:
                geometry, lattice, positions = vasp.parse_poscar(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                raise ValueError("{}: {}".format(label, error)) from error
            if not geometry.species:
                raise ValueError("{} is VASP 4 (no species line)".format(label))
            if first_geometry is None:
                first_geometry, first_lattice = geometry, lattice
                species = [element for element, count in zip(geometry.species, geometry.counts) for _ in range(count)]
            elif geometry != first_geometry:
                raise ValueError("{} has different species or atom counts".format(label))
            elif any(not math.isclose(value, first, rel_tol=1e-8, abs_tol=1e-8)
                     for vector, reference in zip(lattice, first_lattice) for value, first in zip(vector, reference)):
                raise ValueError("{} has different lattice vectors".format(label))
            cell = " ".join(format(value, ".16g") for vector in lattice for value in vector)
            lines.extend((str(len(positions)), 'Lattice="{}" Properties=species:S:1:pos:R:3 image={}'.format(cell, image)))
            lines.extend("{} {:.8f} {:.8f} {:.8f}".format(element, *position)
                         for element, position in zip(species, positions))
        if not lines:
            raise ValueError("no NEB images")
        atomic_text(movie_path, "\n".join(lines) + "\n", overwrite=overwrite)
    except (OSError, ValueError) as error:
        note = "movie.xyz skipped: {}".format(error)
        if notes is None:
            logging.getLogger(__name__).warning(note)
        else:
            notes.append(note)
        return None
    return movie_path


def write_neb_poscar_movie(directory, image_poscars, *, notes=None, overwrite=True):
    """Write a concatenated POSCAR-format movie from ordered NEB images."""
    movie_path = Path(directory) / "movie"
    frames = []
    try:
        for path in map(Path, image_poscars):
            label = "{}/{}".format(path.parent.name, path.name)
            try:
                content = path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
            except OSError as error:
                raise ValueError("{}: {}".format(label, error)) from error
            if not content.strip():
                raise ValueError("{}: empty POSCAR".format(label))
            frames.append(content + "\n")
        if not frames:
            raise ValueError("no NEB images")
        atomic_text(movie_path, "".join(frames), overwrite=overwrite)
    except (OSError, ValueError) as error:
        note = "movie skipped: {}".format(error)
        if notes is None:
            logging.getLogger(__name__).warning(note)
        else:
            notes.append(note)
        return None
    return movie_path


def generate_neb_images(directory, settings, *, images=None, force=False):
    """Generate NEB images when endpoints are available and sync their INCAR."""
    directory = Path(directory)
    cfg = settings["neb"]
    images = vasp.positive_int(cfg["images"] if images is None else images)
    overrides = _neb_overrides(cfg, images)
    result = _generate_images(directory, settings, images, force)
    if result.images:
        path = directory / "INCAR"
        template = None if path.is_file() else "neb"
        result.notes.extend(incar.apply(directory, template, assignments=_assignments(overrides)))
        result.created.append(path)
        movie = write_neb_movie(directory, result.images, notes=result.notes, overwrite=force)
        if movie is not None:
            result.created.append(movie)
        poscar_movie = write_neb_poscar_movie(directory, result.images, notes=result.notes, overwrite=force)
        if poscar_movie is not None:
            result.created.append(poscar_movie)
    return result


def vasp_overrides(calc_type, settings, neb_images=None):
    """Read preparation-specific INCAR overrides with NEB settings taking priority."""
    lines = settings["vasp_gen"]["incar_overrides"].splitlines()
    values = [segment.strip() for line in lines for segment, _ in incar.segments(line) if segment.strip()]
    overrides = incar.parse_overrides(values)
    if calc_type == "neb":
        cfg = settings["neb"]
        images = vasp.positive_int(cfg["images"] if neb_images is None else neb_images)
        overrides.update(_neb_overrides(cfg, images))
    return overrides


def magnetism_overrides(poscar_path, settings):
    """Choose spin tags from the POSCAR species in their original order."""
    cfg = settings["magnetism"]
    if not cfg.getboolean("enabled"):
        return {}, None
    try:
        geometry = vasp.parse_geometry(Path(poscar_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return {}, "自旋设置: 无法读取结构（{}），保留模板 ISPIN".format(error)
    if not geometry.species:
        return {}, "自旋设置: VASP 4 结构无元素名，保留模板 ISPIN"

    element_magmom = {}
    for item in cfg["element_magmom"].split(","):
        if item.strip():
            element, sep, moment = item.partition(":")
            if not sep or not element.strip():
                raise ValueError("Expected element:moment in [magnetism] element_magmom: " + item)
            element_magmom[element.strip().lower()] = moment.strip()

    magnetic = {element.strip().lower() for element in cfg["magnetic_elements"].split(",") if element.strip()}
    elements = [
        element for element in geometry.species
        if element.lower() in magnetic
        and incar.real(element_magmom.get(element.lower(), cfg["default_magmom"])) != 0
    ]
    if not elements:
        return {"ISPIN": "1"}, "自旋设置: 无磁性元素，已设 ISPIN=1"

    overrides = {"ISPIN": "2"}
    note = "自旋设置: 含磁性元素（{}），已设 ISPIN=2".format("、".join(elements))
    if cfg.getboolean("set_magmom"):
        moments = []
        for element, count in zip(geometry.species, geometry.counts):
            key = element.lower()
            moment = (element_magmom.get(key, cfg["default_magmom"]) if key in magnetic
                      else cfg["nonmagnetic_magmom"])
            incar.real(moment)
            moments.append(f"{count}*{moment}")
        overrides["MAGMOM"] = " ".join(moments)
        note += ", MAGMOM=" + overrides["MAGMOM"]
    return overrides, note


def _prepare_neb_inputs(directory, settings, images, force, endpoints):
    result = Preparation()
    if endpoints is None:
        endpoints = neb_endpoints(directory, settings)
    else:
        directory.mkdir(parents=True, exist_ok=True)
        result.add(copy_neb_endpoints(directory, settings, endpoints, force=force))
        endpoints = tuple(directory / name for name in NEB_INPUTS)
    try:
        result.add(_generate_images(directory, settings, images, force, endpoints))
    except TOOL_ERRORS as error:
        result.notes.append("NEB interpolation failed: {}".format(error))
    initial = directory / "00/POSCAR"
    return result, initial if initial.is_file() else endpoints[0]


def atom_fix_enabled(calc_type, settings, override=None):
    cfg = settings["fix_atoms"]
    enabled = cfg.getboolean("enabled") if override is None else override
    return enabled and calc_type in re.split(r"[\s,]+", cfg["apply_types"].strip().lower())


def prepare_vasp_directory(directory, calc_type, settings, *, ntasks, force=False,
                           neb_images=None, fix_atoms_override=None, source=None, endpoints=None,
                           protect_existing=False):
    """Generate INCAR and the enabled structure-dependent VASP inputs."""
    directory = Path(directory)
    overrides = vasp_overrides(calc_type, settings, neb_images)
    incar_path = directory / "INCAR"
    if not force and (incar_path.exists() or incar_path.is_symlink()):
        raise FileExistsError("INCAR already exists in {}; use --force to replace it".format(directory))
    if calc_type != "neb" and source is None:
        source = structure_source(directory)
    poscar = directory / "POSCAR"
    had_poscar = poscar.is_file()
    if source is not None:
        source = Path(source)
        resolve_structure_to_poscar(directory, settings, source=source, force=force)
    result = Preparation(created=[incar_path])
    if source is not None and (not had_poscar or (force and source.resolve() != poscar.resolve())):
        result.created.append(poscar)
    spin_path = poscar if poscar.is_file() else None
    if calc_type == "neb":
        neb_result, initial = _prepare_neb_inputs(directory, settings, int(overrides["IMAGES"]), force, endpoints)
        result.add(neb_result)
        spin_path = initial or spin_path
    elif spin_path is None:
        result.notes.append("当前目录中找不到 POSCAR、.vasp 或 .cif 结构文件。")

    spin = {}
    if spin_path is not None:
        with ExitStack() as stack:
            if spin_path.suffix.lower() == ".cif" and settings["magnetism"].getboolean("enabled"):
                try:
                    spin_path = stack.enter_context(_convert_cif(spin_path, directory, settings))
                except TOOL_ERRORS as error:
                    result.notes.append("自旋设置: 无法转换 NEB 初始结构（{}），保留模板 ISPIN".format(error))
                    spin_path = None
            if spin_path is not None:
                spin, note = magnetism_overrides(spin_path, settings)
                if note:
                    changed = {key: overrides[key] for key in spin if key in overrides and overrides[key] != spin[key]}
                    if changed:
                        note += "（显式覆盖：{}）".format(", ".join(_assignments(changed)))
                    result.notes.append(note)

    final_overrides = {**spin, **overrides}
    result.notes.extend(incar.apply(directory, calc_type, assignments=_assignments(final_overrides),
                                    ntasks=ntasks, force=force))
    fix_paths = [poscar]
    tags = incar.load(incar_path)
    if calc_type == "neb":
        fix_paths = [image / "POSCAR" for image in vasp.image_directories(directory, tags)]
        initial = directory / "00/POSCAR"
        if initial.is_file():
            poscar = initial

    fix_enabled = atom_fix_enabled(calc_type, settings, fix_atoms_override)
    for path in fix_paths:
        if not path.is_file():
            continue
        if calc_type != "freq" and has_selective_dynamics(path):
            suffix = " ({})".format(path.relative_to(directory).as_posix()) if calc_type == "neb" else ""
            result.notes.append(SELECTIVE_NOTE + suffix)
            continue
        if not fix_enabled:
            continue
        try:
            fixed = fix_atoms(path.parent, settings, poscar_path=path, calc_type=calc_type, notes=result.notes)
        except TOOL_ERRORS as error:
            result.notes.append("Atom fixing failed for {}: {}".format(path.relative_to(directory), error))
            continue
        if fixed is None:
            continue
        result.fixed.append(fixed)
        if path not in result.created:
            result.created.append(path)

    if calc_type == "neb":
        image_poscars = [image / "POSCAR" for image in vasp.image_directories(directory, tags, endpoints=True)]
        missing = [path.relative_to(directory).as_posix() for path in image_poscars if not path.is_file()]
        if missing:
            result.notes.append("NEB images missing: {}. movie.xyz skipped.".format(", ".join(missing)))
        else:
            movie = write_neb_movie(directory, image_poscars, notes=result.notes, overwrite=force)
            if movie is not None:
                result.created.append(movie)
            poscar_movie = write_neb_poscar_movie(directory, image_poscars, notes=result.notes, overwrite=force)
            if poscar_movie is not None:
                result.created.append(poscar_movie)

    if poscar.is_file():
        if not vasp.nonempty(directory / "KPOINTS"):
            result.add(generate_kpoints(directory, calc_type, settings, incar_tags=tags, poscar_path=poscar))
        if not vasp.nonempty(directory / "POTCAR"):
            result.add(generate_potcar(directory, settings, poscar_path=poscar))
    return result
