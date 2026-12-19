"""Report workspace input problems and unavailable cluster settings."""

import os
import shutil
from fnmatch import fnmatch
from pathlib import Path

from . import incar, prep, vasp


PATHS = {
    "vasp": ("intel_setvars", "bin_dir"),
    "vasp_coarse": ("intel_setvars", "bin_dir"),
    "vasp_vtst": ("intel_setvars", "bin_dir"),
    "cp2k": ("gcc_lib_dir", "intel_setvars", "root"),
    "gaussian": ("root",),
    "gromacs": ("gmxrc",),
    "lammps": ("root", "conda_sh"),
    "raspa": ("setup", "root"),
}


def _files(root):
    if root.is_file():
        yield root
        return
    for parent, children, files in os.walk(str(root), onerror=vasp._walk_error):
        children[:] = sorted(child for child in children if not child.startswith(".")
                             and child.lower() not in {"__pycache__", "build", "dist"})
        for name in sorted(files):
            yield Path(parent) / name


def inspect(path, config, ntasks=None):
    root = Path(path).resolve()
    if not root.exists():
        raise ValueError("Path does not exist: {}".format(path))
    ntasks = ntasks or vasp.positive_int(config["slurm"]["ntasks"])
    errors = warnings = info = 0

    def report(level, message):
        nonlocal errors, warnings, info
        errors += level == "ERROR"
        warnings += level == "WARN"
        info += level == "INFO"
        print("[{}] {}".format(level, message))

    for file in _files(root):
        relative = file.relative_to(root if root.is_dir() else root.parent)
        is_incar = file.name == "INCAR" or file.parent.name in {"INCAR", "incar"} and file.name in incar.TEMPLATES
        shell = file.suffix == ".sh"
        if shell or is_incar or file.suffix in {".py", ".toml", ".md"} or fnmatch(file.name, "*.ini*"):
            contents = file.read_bytes()
            if b"\r" in contents:
                report("ERROR", "{} contains CR/CRLF bytes".format(relative))
            if not contents.endswith(b"\n"):
                report("ERROR", "{} is missing a trailing LF".format(relative))
            if shell and not contents.startswith(b"#!/"):
                report("ERROR", "{} needs a shebang (#!) on line 1".format(relative))
        if is_incar:
            tags = incar.load(file)
            if not tags:
                report("ERROR", "{} contains no INCAR assignments".format(relative))
            for warning in incar.validate(tags, file.parent, ntasks):
                report("WARN", "{}: {}".format(relative, warning))
        if file.name == "CONTCAR" and not vasp.validate_contcar(file):
            report("WARN", "{} is an invalid or truncated CONTCAR".format(relative))

    skip = vasp.skip_patterns(os.environ.get("SKIP_DIRS", config["vasp"]["skip_dirs"])) + ("dist",)
    if root.is_dir():
        for directory in vasp.discover_calculations([root], skip):
            missing = vasp.missing_inputs(directory)
            if missing:
                report("ERROR", "{} missing VASP inputs: {}".format(
                    directory.relative_to(root), ", ".join(missing)
                ))

    env = os.environ.copy()
    for section, keys in PATHS.items():
        for key in keys:
            value = config[section][key].strip()
            if value and not Path(value).expanduser().exists():
                report("INFO", "[{}] {} unavailable on this host: {}".format(section, key, value))
    for section, key, command in (
        ("slurm", "sbatch", config["slurm"]["sbatch"]),
        ("slurm", "mpi_cmd", config["slurm"]["mpi_cmd"]),
        *((section, "command", config[section]["command"]) for section in PATHS),
        ("lobster", "command", config["lobster"]["command"]),
    ):
        if not command or (section == "slurm" and key == "mpi_cmd" and command == "direct"):
            continue
        search = config[section].get("bin_dir") or ""
        if section == "cp2k" and config[section]["root"]:
            search = str(Path(config[section]["root"]) / "exe" / "local")
        command_env = {**env, "PATH": os.pathsep.join(filter(None, [search, env.get("PATH")]))}
        try:
            vasp.command_args(command, command_env)
        except (OSError, ValueError):
            report("INFO", "[{}] {} unavailable on this host: {}".format(section, key, command))
    for key in ("vaspkit", "nebmake"):
        try:
            prep.tool_command(config, key)
        except (OSError, ValueError):
            report("INFO", "[tools] {} unavailable on this host: {}".format(
                key, config["tools"][key] or "not configured"))
    for section, command, root_key, suffix in (
        ("gaussian", "g16", "root", "g16/g16"),
        ("lammps", "lmp_mpi", "root", "install/bin/lmp_mpi"),
        ("raspa", "simulate", "root", "bin/simulate"),
    ):
        if config[section]["command"]:
            continue
        binary_root = config[section][root_key]
        candidates = [command]
        if section == "gaussian":
            candidates.append("g09")
        rooted = bool(binary_root and (Path(binary_root) / suffix).is_file())
        if section == "gaussian" and binary_root:
            rooted |= (Path(binary_root) / "g09/g09").is_file()
        if not rooted and not any(shutil.which(candidate) for candidate in candidates):
            report("INFO", "[{}] executable unavailable on this host: {}".format(section, "/".join(candidates)))

    print("Doctor: {} errors, {} warnings, {} info".format(errors, warnings, info))
    return int(bool(errors))
