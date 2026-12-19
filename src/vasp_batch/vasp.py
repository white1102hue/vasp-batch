"""VASP input discovery, geometry restarts, and batch execution."""

import fnmatch
import math
import os
import re
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Tuple

from . import incar
from .config import DEFAULTS, atomic_text, atomic_write, backup, file_lock, lf_bytes, run_id, write_csv


FINISHED = "FINISHED"
UNCONVERGED = "UNCONVERGED"
FAILED = "FAILED"
RESULT_HEADER = ("Folder", "Status", "Energy(eV)", "Runtime(h)", "CompletedAt")
ARCHIVE_FILES = ("OUTCAR", "OSZICAR", "vasp.out", "vasp_completed_at.txt")
DEFAULT_SKIP = DEFAULTS["vasp"]["skip_dirs"]
WORKSPACE_SKIP = "incar,script,src,tests,build," + DEFAULT_SKIP
BINARIES = ("vasp_std", "vasp_gam", "vasp_ncl")


def nonempty(path):
    return path.is_file() and path.stat().st_size > 0


def skip_patterns(skip_dirs):
    values = re.split(r"[\s,]+", skip_dirs) if isinstance(skip_dirs, str) else skip_dirs or ()
    return tuple(value.lower() for value in values if value)


def ignored_directory(directory, patterns):
    name = directory.name.lower()
    return name.startswith(".") or any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def discover(directories, predicate, skip_dirs=DEFAULT_SKIP):
    patterns = skip_patterns(skip_dirs)
    found = []
    seen = set()
    for entry in directories or ["."]:
        root = Path(entry).resolve()
        if not root.is_dir():
            raise ValueError("Directory does not exist: {}".format(entry))
        for parent, children, _ in os.walk(str(root), onerror=_walk_error):
            directory = Path(parent)
            if directory in seen:
                children.clear()
                continue
            seen.add(directory)
            if predicate(directory):
                found.append(directory)
                children.clear()
            else:
                children[:] = sorted(
                    child for child in children if not ignored_directory(directory / child, patterns)
                )
    return found


def _walk_error(error):
    raise error


def is_calculation(directory):
    if (directory / "POSCAR").is_file():
        return True
    tags = incar.load(directory / "INCAR")
    return incar.integer(tags, "IMAGES") > 0 or (
        "IMAGES" in tags and (directory / "00" / "POSCAR").is_file()
    )


def discover_calculations(directories=(), skip_dirs=DEFAULT_SKIP):
    return discover(directories, is_calculation, skip_dirs)


def image_directories(directory, tags, endpoints=False):
    images = incar.integer(tags, "IMAGES")
    if images <= 0:
        return []
    indices = range(images + 2) if endpoints else range(1, images + 1)
    return [directory / "{:02d}".format(i) for i in indices]


def missing_inputs(directory, tags=None):
    directory = Path(directory)
    tags = incar.load(directory / "INCAR") if tags is None else tags
    images = image_directories(directory, tags, endpoints=True)
    geometry = [image / "POSCAR" for image in images] if images else [directory / "POSCAR"]
    files = geometry + [directory / "INCAR", directory / "POTCAR"]
    if (directory / "KPOINTS").exists() or not incar.has_kspacing(tags):
        files.append(directory / "KPOINTS")
    return [path.relative_to(directory).as_posix() for path in files if not nonempty(path)]


@dataclass(frozen=True)
class Geometry:
    species: Tuple[str, ...]
    counts: Tuple[int, ...]


def _poscar_fields(line):
    return re.split(r"[#!]", line, maxsplit=1)[0].split()


def _parse_lattice(lines):
    if len(lines) < 5:
        raise ValueError("Missing POSCAR lattice header")
    scale = tuple(map(incar.real, _poscar_fields(lines[1])))
    if not (len(scale) == 1 and scale[0] != 0 or len(scale) == 3 and min(scale) > 0):
        raise ValueError("Invalid lattice scale")
    lattice = tuple(tuple(map(incar.real, _poscar_fields(line))) for line in lines[2:5])
    if any(len(vector) != 3 for vector in lattice):
        raise ValueError("Expected three components per lattice vector")
    (a, b, c), (d, e, f), (g, h, i) = lattice
    volume = a * (e * i - f * h) + b * (f * g - d * i) + c * (d * h - e * g)
    if volume == 0 or not math.isfinite(volume):
        raise ValueError("Lattice vectors do not form a valid cell")
    return lattice, scale, volume


def _scale_lattice(lattice, scale, volume):
    if len(scale) == 1:
        factor = scale[0]
        if factor < 0:
            factor = (-factor / abs(volume)) ** (1.0 / 3.0)
        scale = (factor,) * 3
    scaled = tuple(tuple(value * factor for value, factor in zip(vector, scale)) for vector in lattice)
    if not all(math.isfinite(value) for vector in scaled for value in vector) or min(scale) <= 0:
        raise ValueError("Invalid scaled lattice")
    return scaled, scale


def parse_poscar_lattice(lines):
    """Read the first five POSCAR lines and return the lattice vectors in angstroms."""
    lattice, _ = _scale_lattice(*_parse_lattice(lines))
    return lattice


def _parse_poscar(text, *, validate_flags):
    lines = text.splitlines()
    if len(lines) < 7 or not lines[0].strip():
        raise ValueError("Missing POSCAR comment or header lines")

    def fields(index):
        return _poscar_fields(lines[index])

    cell = _parse_lattice(lines)

    index = 5
    species = ()
    tokens = fields(index)
    if tokens and all(re.fullmatch(r"[A-Za-z][A-Za-z0-9_+-]*", token) for token in tokens):
        species = tuple(tokens)
        index += 1
        tokens = fields(index)
    if not tokens or any(not re.fullmatch(r"[+]?[0-9]+", token) for token in tokens):
        raise ValueError("Invalid atom counts")
    counts = tuple(map(int, tokens))
    if min(counts) < 1 or (species and len(species) != len(counts)):
        raise ValueError("Atom counts must be positive and match the species")

    index += 1
    mode = " ".join(fields(index)).lower() if index < len(lines) else ""
    selective = mode in {"s", "selective dynamics"}
    if selective:
        index += 1
        mode = " ".join(fields(index)).lower() if index < len(lines) else ""
    if mode not in {"d", "direct", "c", "cartesian", "k", "kartesian"}:
        raise ValueError("Expected Direct or Cartesian coordinates")
    end = index + 1 + sum(counts)
    if len(lines) < end:
        raise ValueError("Truncated atomic coordinates")
    coordinates = []
    for index in range(index + 1, end):
        row = fields(index)
        if len(row) < 3:
            raise ValueError("Missing coordinates on line {}".format(index + 1))
        coordinates.append(tuple(map(incar.real, row[:3])))
        if validate_flags and selective and (len(row) < 6 or any(flag.upper() not in {"T", "F"} for flag in row[3:6])):
            raise ValueError("Invalid selective dynamics flags on line {}".format(index + 1))
    return Geometry(species, counts), cell, mode in {"d", "direct"}, coordinates


def parse_geometry(text):
    """Validate a restart structure and return its species and atom counts."""
    geometry, _, _, _ = _parse_poscar(text, validate_flags=True)
    return geometry


def parse_poscar(text):
    """Return geometry, lattice, and Cartesian positions in angstroms, ignoring dynamics flags."""
    geometry, cell, direct, coordinates = _parse_poscar(text, validate_flags=False)
    lattice, scale = _scale_lattice(*cell)
    if direct:
        positions = [tuple(sum(value * component for value, component in zip(row, axis))
                           for axis in zip(*lattice)) for row in coordinates]
    else:
        positions = [tuple(value * factor for value, factor in zip(row, scale)) for row in coordinates]
    if not all(math.isfinite(value) for row in positions for value in row):
        raise ValueError("Non-finite Cartesian coordinates")
    return geometry, lattice, positions


def validate_contcar(path):
    try:
        parse_geometry(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return True


def is_geometry_job(tags):
    return incar.integer(tags, "NSW") > 0 and incar.integer(tags, "IBRION", 0) not in {-1, 5, 6, 7, 8}


def requires_ionic_convergence(tags):
    return is_geometry_job(tags) and (
        incar.integer(tags, "IBRION", 0) != 0 or incar.integer(tags, "IMAGES") > 0
    )


def prepare_run(directory, identifier, force_restart=False, restart_endpoints=False):
    directory = Path(directory)
    tags = incar.load(directory / "INCAR")
    images = image_directories(directory, tags, endpoints=restart_endpoints)
    notes = []
    if force_restart or is_geometry_job(tags):
        for target in images or [directory]:
            source = target / "CONTCAR"
            if not source.exists():
                continue
            poscar = target / "POSCAR"
            try:
                contents = source.read_bytes()
                new = parse_geometry(contents.decode("utf-8"))
            except ValueError as error:
                notes.append("Ignoring invalid {}: {}".format(source.relative_to(directory), error))
                continue
            try:
                old = parse_geometry(poscar.read_text(encoding="utf-8"))
            except ValueError:
                old = None
            if old and (old.counts != new.counts or (old.species and new.species and old.species != new.species)):
                notes.append("Ignoring {}: species or counts differ from POSCAR".format(source.relative_to(directory)))
                continue
            backup(poscar, identifier)
            atomic_write(poscar, contents)
            notes.append("Restart geometry: {} -> {}".format(source.relative_to(directory),
                                                             poscar.relative_to(directory)))
    for target in [directory] + images:
        for filename in ARCHIVE_FILES:
            path = target / filename
            if path.exists():
                path.replace(path.with_name(filename + ".before_" + identifier))
    return notes


ITERATION = re.compile(r"\bIteration\s+(\d+)\s*\(\s*(\d+)\s*\)", re.I)
ENERGY = re.compile(r"energy\s*\(\s*sigma\s*[-=]>\s*0\s*\)\s*=\s*(" + incar.NUMBER + r")(?![\w.])", re.I)
ELAPSED = re.compile(r"Elapsed time\s*\(sec\)\s*:\s*(" + incar.NUMBER + r")", re.I)
SETTING = re.compile(r"^\s*(NELM|NSW|IBRION|IMAGES)\s*=\s*([+-]?\d+)\b", re.I)
SCF_LINE = re.compile(r"^\s*[A-Z][A-Z0-9-]*:\s+(\d+)\s+")
IONIC_LINE = re.compile(r"^\s*(\d+)\s+(?:F|T)\s*=")
SCF_CONVERGED = re.compile(r"\b(?:aborting loop because\s+EDIFF\s+is\s+reached|electronic (?:SCF )?converged)\b", re.I)
SCF_FAILED = re.compile(
    r"electronic (?:self-consistency|SCF|convergence).*"
    r"(?:not (?:achieved|reached|converged)|failed|did not converge)|"
    r"(?:did not|failed to) (?:achieve convergence|reach electronic convergence).*NELM",
    re.I,
)
IONIC_CONVERGED = re.compile(r"reached required accuracy|(?:NEB|dimer|OPT):\s*(?:has\s+)?converged", re.I)
FATAL = re.compile(r"very serious problems|internal error in subroutine(?!\s+IBZKPT\b)|error reading item|"
                   r"error:\s+.*(?:ZBRENT|EDDDAV|BRMIX)|MPI_ABORT", re.I)
PROCESS_EXIT = re.compile(r"^\[vasp-batch\] exit code: (-?\d+)\s*$")


@dataclass
class Output:
    timing: bool = False
    ionic_converged: bool = False
    electronic_failed: bool = False
    fatal: bool = False
    ionic_steps: int = 0
    energy: Optional[float] = None
    seconds: Optional[float] = None


@dataclass
class Analysis:
    status: str
    reason: str
    energy: Optional[float] = None
    seconds: Optional[float] = None


def _lines(path):
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            yield from stream
    except FileNotFoundError:
        return


def _oszicar_steps(path):
    steps = {}
    scf_steps = 0
    for line in _lines(path):
        match = SCF_LINE.match(line)
        if match:
            scf_steps = max(scf_steps, int(match[1]))
        match = IONIC_LINE.match(line)
        if match:
            steps[int(match[1])] = scf_steps
            scf_steps = 0
    if scf_steps:
        steps[max(steps, default=0) + 1] = scf_steps
    return steps


def _scan_output(path, tags):
    output = Output()
    settings = dict(tags)
    cycles = {}
    ionic_step = 0
    for line in _lines(path):
        match = SETTING.match(line)
        if match:
            settings[match[1].upper()] = match[2]
        match = ITERATION.search(line)
        if match:
            ionic_step, iteration = map(int, match.groups())
            cycles[ionic_step] = (iteration, False)
        if SCF_CONVERGED.search(line):
            steps, _ = cycles.get(ionic_step, (0, False))
            cycles[ionic_step] = (steps, True)
        if SCF_FAILED.search(line):
            output.electronic_failed = True
        if IONIC_CONVERGED.search(line):
            output.ionic_converged = True
        if line.lstrip().lower().startswith("general timing"):
            output.timing = True
        if FATAL.search(line):
            output.fatal = True
        match = ENERGY.search(line)
        if match:
            try:
                output.energy = incar.real(match[1])
            except ValueError:
                pass
        match = ELAPSED.search(line)
        if match:
            try:
                output.seconds = incar.real(match[1])
            except ValueError:
                pass
    oszicar = _oszicar_steps(path.with_name("OSZICAR"))
    nelm = max(1, incar.integer(settings, "NELM", 60))
    for index in cycles.keys() | oszicar.keys():
        steps, converged = cycles.get(index, (0, False))
        if not converged and max(steps, oszicar.get(index, 0)) >= nelm:
            output.electronic_failed = True
    output.ionic_steps = max(max(cycles, default=0), max(oszicar, default=0))
    return output, settings


def analyze_outcar(path, tags=None):
    path = Path(path)
    tags = incar.load(path.parent / "INCAR") if tags is None else tags
    output, settings = _scan_output(path, tags)
    return _classify([output], settings, output.ionic_converged, output.fatal)


def extract_contcars(directories=None, *, output_dir=Path("CONTCARs"), skip_dirs=None):
    """Extract finished non-NEB structures from jobs or immediate children of scan roots."""
    output_dir = Path(output_dir)
    output_location = output_dir.resolve()
    patterns = skip_patterns(WORKSPACE_SKIP) + skip_patterns(skip_dirs)
    markers = ("INCAR", "POSCAR", "OUTCAR", "CONTCAR", "00/POSCAR")
    targets = {}
    for entry in directories or ["."]:
        root = Path(entry)
        if not root.is_dir():
            raise ValueError("Directory does not exist: {}".format(entry))
        if root.resolve() == output_location or (directories and root.name and ignored_directory(root, patterns)):
            continue
        is_job = directories and root.name and any((root / name).is_file() for name in markers)
        candidates = [root] if is_job else sorted(root.iterdir())
        for directory in candidates:
            if not directory.is_dir() or ignored_directory(directory, patterns):
                continue
            resolved = directory.resolve()
            if resolved != output_location and any((directory / name).is_file() for name in markers):
                targets.setdefault(resolved, directory)

    extracted = 0
    names = set()
    skipped = {"NEB": 0, "not finished": 0, "missing or invalid CONTCAR": 0, "duplicate name": 0}
    for directory in targets.values():
        tags = incar.load(directory / "INCAR")
        if incar.integer(tags, "IMAGES") > 0 or (directory / "00/POSCAR").is_file():
            skipped["NEB"] += 1
            continue
        if analyze_outcar(directory / "OUTCAR", tags).status != FINISHED:
            skipped["not finished"] += 1
            continue
        try:
            contents = (directory / "CONTCAR").read_bytes()
            parse_geometry(contents.decode("utf-8"))
        except (OSError, ValueError):
            skipped["missing or invalid CONTCAR"] += 1
            continue
        name = directory.name + ".vasp"
        if name.lower() in names:
            skipped["duplicate name"] += 1
            print("Skipping {}: another calculation already produced {}".format(directory, name))
            continue
        output_dir.mkdir(parents=True, exist_ok=True)
        atomic_write(output_dir / name, lf_bytes(contents))
        names.add(name.lower())
        extracted += 1
    details = ", ".join("{}: {}".format(reason, count) for reason, count in skipped.items() if count)
    print("Extracted {} CONTCAR(s) to {}. Skipped {}{}.".format(
        extracted, output_dir, sum(skipped.values()), " (" + details + ")" if details else ""))
    return 0


def _classify(outputs, tags, ionic_converged, fatal=False):
    energies = [output.energy for output in outputs if output.energy is not None]
    elapsed = [output.seconds for output in outputs if output.seconds is not None]
    energy = max(energies, default=None)
    seconds = max(elapsed, default=None)
    if fatal or any(output.fatal for output in outputs):
        return Analysis(FAILED, "VASP or MPI reported an error", energy, seconds)
    if not all(output.timing for output in outputs):
        return Analysis(FAILED, "Missing OUTCAR timing footer", energy, seconds)
    if any(output.electronic_failed for output in outputs):
        return Analysis(UNCONVERGED, "Electronic convergence failed or reached NELM", energy, seconds)
    if requires_ionic_convergence(tags) and not ionic_converged:
        hit_limit = any(output.ionic_steps >= incar.integer(tags, "NSW") for output in outputs)
        reason = "Reached NSW without ionic convergence" if hit_limit else "No ionic convergence marker"
        return Analysis(UNCONVERGED, reason, energy, seconds)
    return Analysis(FINISHED, "Completed", energy, seconds)


def analyze_calculation(directory, returncode=0):
    tags = incar.load(directory / "INCAR")
    images = image_directories(directory, tags)
    root, recorded = _scan_output(directory / "OUTCAR", tags)
    outputs = [_scan_output(image / "OUTCAR", tags)[0] for image in images] if images else [root]
    ionic = root.ionic_converged or any(output.ionic_converged for output in outputs)
    fatal = bool(returncode or root.fatal)
    for line in _lines(directory / "vasp.out"):
        match = PROCESS_EXIT.match(line)
        fatal |= bool(match and int(match[1])) or bool(FATAL.search(line))
        ionic |= bool(IONIC_CONVERGED.search(line))
    return _classify(outputs, recorded, ionic, fatal)


def positive_int(value):
    if not re.fullmatch(r"[0-9]+", str(value)) or int(value) < 1:
        raise ValueError("Expected a positive integer, got {!r}".format(value))
    return int(value)


def enabled(value):
    return value.strip().lower() in {"1", "yes", "true", "on"}


def effective_tasks(ntasks, config, local=False):
    ranks = {}
    for key in ("SLURM_NTASKS", "SLURM_NPROCS"):
        if os.environ.get(key):
            try:
                ranks[key] = positive_int(os.environ[key])
            except ValueError as error:
                raise ValueError("Invalid {}: {}".format(key, error)) from error
    allocated = ranks.get("SLURM_NTASKS", ranks.get("SLURM_NPROCS"))
    if ntasks is not None:
        ntasks = positive_int(ntasks)
        if allocated and ntasks > allocated:
            raise ValueError("--ntasks exceeds the {} allocated Slurm tasks".format(allocated))
        return ntasks
    return allocated or (1 if local else positive_int(config["slurm"]["ntasks"]))


def enter_submit_directory():
    if os.environ.get("SLURM_SUBMIT_DIR"):
        os.chdir(os.environ["SLURM_SUBMIT_DIR"])


def command_args(command, environment):
    if not command.strip():
        raise ValueError("Executable command is empty")
    args = [command] if Path(command).is_file() else shlex.split(command)
    program = shutil.which(args[0], path=environment.get("PATH"))
    if not program:
        raise ValueError("Executable not found: {}".format(args[0]))
    return [str(Path(program).absolute())] + args[1:]


def vasp_environment(config, vtst, local, coarse=False):
    section = config["vasp_vtst" if vtst else ("vasp_coarse" if coarse else "vasp")]
    updates = {
        "INTEL_SETVARS": section["intel_setvars"],
        "VASP_BIN_DIR": section["bin_dir"],
        "VASP_MODULES": section["modules"],
        "VASP_CMD": section["command"],
        "VASP_USE_MACHINEFILE": section.get("use_machinefile", "no"),
        "VASP_MACHINEFILE_FLAG": section.get("machinefile_flag", "-machinefile" if coarse else "-f"),
        "MPI_CMD": config["slurm"]["mpi_cmd"],
    }
    env = os.environ.copy()
    for key, value in updates.items():
        env.setdefault(key, value)
    if (
        local and "INTEL_SETVARS" not in os.environ
        and env["INTEL_SETVARS"] and not Path(env["INTEL_SETVARS"]).is_file()
    ):
        print("WARNING: Intel setup unavailable locally: {}".format(env["INTEL_SETVARS"]))
        env["INTEL_SETVARS"] = ""
    if env["INTEL_SETVARS"] and not Path(env["INTEL_SETVARS"]).is_file():
        raise ValueError("Intel setup script not found: {}".format(env["INTEL_SETVARS"]))
    if env["INTEL_SETVARS"] or env["VASP_MODULES"]:
        bash = shutil.which("bash")
        if not bash:
            raise ValueError("Bash is required for Intel or VASP module setup")
        module_load = (
            'module load "${modules[@]}" >&2 || exit 2'
            if coarse or enabled(env.get("VASP_USE_MACHINEFILE", "no"))
            else 'module purge >&2 && module load "${modules[@]}" >&2 || exit 2'
        )
        shell = """
if [[ -n $VASP_MODULES ]]; then
    type module >/dev/null 2>&1 || { echo "ERROR: module command unavailable" >&2; exit 2; }
    read -r -a modules <<< "$VASP_MODULES"
    """ + module_load + """
fi
if [[ -n $INTEL_SETVARS ]]; then
    intel_log=$(mktemp) || exit 2
    if ! source "$INTEL_SETVARS" >"$intel_log" 2>&1; then
        cat -- "$intel_log" >&2
        rm -f -- "$intel_log"
        exit 2
    fi
    rm -f -- "$intel_log"
fi
printf '\\0'
env -0
"""
        result = subprocess.run([bash, "-lc", shell], env=env, stdout=subprocess.PIPE, check=True)
        _, _, snapshot = result.stdout.partition(b"\0")
        loaded = dict(os.fsdecode(item).split("=", 1) for item in snapshot.split(b"\0") if b"=" in item)
        if not loaded:
            raise ValueError("Cluster setup did not return its environment")
        for key in ("VASP_CMD", "MPI_CMD", "VASP_BIN_DIR", "VASP_USE_MACHINEFILE", "VASP_MACHINEFILE_FLAG"):
            loaded.setdefault(key, env[key])
        env = loaded
    if env["VASP_BIN_DIR"]:
        env["PATH"] = env["VASP_BIN_DIR"] + os.pathsep + env.get("PATH", "")
    env.update(OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", LC_ALL="C")
    return env


def _completion(directory):
    path = directory / "vasp_completed_at.txt"
    if not path.is_file():
        return "NA"
    stamp = path.read_text(encoding="utf-8", errors="replace").strip()
    try:
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return "NA"
    return stamp if parsed.tzinfo and "T" in stamp else "NA"


def _label(directory):
    return os.path.relpath(str(directory)) if directory.drive == Path.cwd().drive else str(directory)


def _row(directory, analysis, completed="NA"):
    energy = "NA" if analysis.energy is None else "{:.15g}".format(analysis.energy)
    runtime = "NA" if analysis.seconds is None else "{:.3f}".format(analysis.seconds / 3600)
    return (_label(directory), analysis.status, energy, runtime, completed)


def status_report(directories, skip_dirs, csv_path=None):
    targets = discover_calculations(directories, skip_dirs)
    print("{:<28} {:<13} {:>16} {:>12}  {}".format(*RESULT_HEADER))
    rows = []
    for directory in targets:
        analysis = analyze_calculation(directory)
        if not any((directory / name).exists() for name in ("OUTCAR", "vasp.out")):
            images = image_directories(directory, incar.load(directory / "INCAR"))
            if not any((image / "OUTCAR").exists() for image in images):
                missing = missing_inputs(directory)
                analysis = Analysis("INCOMPLETE" if missing else "READY",
                                    "Missing " + ", ".join(missing) if missing else "Ready to run")
        row = _row(directory, analysis, _completion(directory))
        rows.append(row)
        print("{:<28} {:<13} {:>16} {:>12}  {}  {}".format(*row, analysis.reason))
    if csv_path:
        write_csv(csv_path, RESULT_HEADER, rows)
    if not targets:
        print("No VASP calculations found.")
    return 0


def _limits():
    if os.name == "posix":
        import resource

        for limit in (resource.RLIMIT_STACK, resource.RLIMIT_MEMLOCK):
            try:
                _, hard = resource.getrlimit(limit)
                resource.setrlimit(limit, (hard, hard))
            except OSError as error:
                print("WARNING: Could not raise launch resource limit: {}".format(error))


def _run_one(directory, args, config, ntasks, identifier, launch):
    if not args.force:
        previous = analyze_calculation(directory)
        if previous.status == FINISHED:
            print("SKIP {} (already converged)".format(_label(directory)))
            return previous, _completion(directory)
    tags = incar.load(directory / "INCAR")
    for warning in incar.validate(tags, directory, ntasks):
        print("WARNING {}: {}".format(_label(directory), warning))
    missing = missing_inputs(directory, tags)
    if missing:
        return Analysis(FAILED, "Missing or empty inputs: " + ", ".join(missing)), "NA"
    _, issue = incar.task_layout(tags, ntasks)
    if issue:
        return Analysis(FAILED, issue), "NA"
    if "IMAGES" in tags and (not re.fullmatch(r"[+-]?[0-9]+", tags["IMAGES"])
                             or incar.integer(tags, "IMAGES") < 0):
        return Analysis(FAILED, "IMAGES must be a non-negative integer"), "NA"
    if args.dry_run:
        return Analysis("WOULD_RUN", "Inputs ready for {} MPI ranks".format(ntasks)), "NA"
    env, command = launch()
    force_restart = args.force_restart or enabled(os.environ.get("FORCE_CONTCAR_RESTART", "0"))
    restart_endpoints = args.restart_endpoints or enabled(os.environ.get(
        "RESTART_ENDPOINTS", config["vasp"]["restart_endpoints"]
    ))
    for note in prepare_run(directory, identifier, force_restart, restart_endpoints):
        print("{}: {}".format(_label(directory), note))
    print("RUN {} with {} MPI ranks".format(_label(directory), ntasks), flush=True)
    start = time.monotonic()
    with (directory / "vasp.out").open("wb") as log:
        result = subprocess.run(command, cwd=str(directory), env=env, stdout=log, stderr=subprocess.STDOUT)
        log.write("\n[vasp-batch] exit code: {}\n".format(result.returncode).encode("ascii"))
    completed = datetime.now(timezone.utc).isoformat(timespec="seconds")
    analysis = analyze_calculation(directory, result.returncode)
    analysis.seconds = time.monotonic() - start
    if analysis.status in (FINISHED, UNCONVERGED):
        atomic_text(directory / "vasp_completed_at.txt", completed)
    else:
        completed = "NA"
    return analysis, completed


def run_batch(args, config):
    enter_submit_directory()
    local = args.local or enabled(os.environ.get("ALLOW_LOCAL", config["vasp"]["allow_local"]))
    in_slurm = bool(os.environ.get("SLURM_JOB_ID"))
    if not (in_slurm or local or args.dry_run):
        raise ValueError("Submit with sbatch or explicitly enable --local / ALLOW_LOCAL=1")
    ntasks = effective_tasks(args.ntasks, config, local and not in_slurm)
    skip_dirs = os.environ.get("SKIP_DIRS", config["vasp"]["skip_dirs"])
    targets = discover_calculations(args.dirs, skip_dirs)
    if not targets:
        raise ValueError("No VASP calculations found")
    vtst = args.vtst or enabled(os.environ.get("VTST_MODE", "0"))
    coarse = getattr(args, "coarse", False) or enabled(os.environ.get("COARSE_MODE", "0"))
    if vtst and coarse:
        raise ValueError("--vtst and --coarse cannot be used together")
    if (
        coarse and args.ntasks is None
        and not os.environ.get("SLURM_NTASKS") and not os.environ.get("SLURM_NPROCS")
        and not (local and not in_slurm)
    ):
        ntasks = positive_int(config["vasp_coarse"]["ntasks"])
    identifier = run_id()
    result_file = Path(args.result).resolve()
    fail_unconverged = config["vasp"].getboolean("fail_on_unconverged")
    runtime = None
    nodefile = None

    def launch():
        nonlocal runtime, nodefile
        if runtime is None:
            env = vasp_environment(config, vtst, local and not in_slurm, coarse=coarse)
            command = command_args(args.binary or env["VASP_CMD"], env)
            if env["MPI_CMD"] == "direct":
                if ntasks != 1:
                    raise ValueError("MPI_CMD=direct requires one MPI rank")
            else:
                mpi_args = ["-np", str(ntasks)]
                if (
                    enabled(env.get("VASP_USE_MACHINEFILE", "no"))
                    and in_slurm
                ):
                    srun = shutil.which("srun", path=env.get("PATH"))
                    if srun:
                        listed = subprocess.run([srun, "hostname"], env=env, stdout=subprocess.PIPE, check=True)
                        hosts = sorted(
                            line.strip() for line in listed.stdout.decode("utf-8", errors="replace").splitlines()
                            if line.strip()
                        )
                        nodefile = Path.cwd() / ("nodefile." + os.environ["SLURM_JOB_ID"])
                        atomic_text(nodefile, "\n".join(hosts) + "\n")
                        flag = env.get("VASP_MACHINEFILE_FLAG") or ("-machinefile" if coarse else "-f")
                        mpi_args = ["-n" if coarse else "-np", str(ntasks), flag, str(nodefile.resolve())]
                command = command_args(env["MPI_CMD"], env) + mpi_args + command
            _limits()
            runtime = env, command
        return runtime

    def process():
        failed = 0
        unconverged = 0
        rows = []
        if not args.dry_run and result_file.exists():
            backup(result_file, identifier)
        for directory in targets:
            try:
                if args.dry_run:
                    analysis, completed = _run_one(directory, args, config, ntasks, identifier, launch)
                else:
                    with file_lock(directory / ".vasp-batch.lock"):
                        analysis, completed = _run_one(directory, args, config, ntasks, identifier, launch)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                analysis, completed = Analysis(FAILED, str(error)), "NA"
            if analysis.status == FINISHED and analysis.energy is None:
                print("WARNING {}: no energy(sigma->0) found".format(_label(directory)))
            rows.append(_row(directory, analysis, completed))
            if not args.dry_run:
                write_csv(result_file, RESULT_HEADER, rows)
            print("{} {}: {}".format(analysis.status, _label(directory), analysis.reason), flush=True)
            failed += analysis.status == FAILED
            unconverged += analysis.status == UNCONVERGED
            if args.fail_fast and (failed or (unconverged and fail_unconverged)):
                break
        print("Batch complete: total={}, failed={}, unconverged={}".format(len(rows), failed, unconverged))
        return int(bool(failed or (unconverged and fail_unconverged)))

    try:
        if args.dry_run:
            return process()
        with file_lock(result_file.with_name("." + result_file.name + ".lock")):
            return process()
    finally:
        if nodefile is not None:
            nodefile.unlink(missing_ok=True)
