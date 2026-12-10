"""Create LOBSTER input, run projections, and summarize ICOHP data."""

import os
import re
import subprocess

from . import incar, vasp
from .config import atomic_text, file_lock, run_id, write_csv


SPILLING = re.compile(r"\babs\.?\s+charge\s+spilling\b[^%]*?(" + incar.NUMBER + r")\s*%", re.I)
SPIN = re.compile(r"\bspin\s*(?:channel\s*)?[:=#]?\s*(1|2|up|down)\b", re.I)
COMPLETION = re.compile(r"\bfinished\s+in\b", re.I)
FATAL = re.compile(r"^\s*(?:ERROR|FATAL)\b", re.I)
PROCESS_EXIT = re.compile(r"^\[vasp-batch\] exit code: (-?\d+)\s*$")
ELEMENT = re.compile(r"([A-Z][a-z]?)(?:_[A-Za-z0-9]+)*")
POTCAR_TITLE = re.compile(r"^\s*TITEL\s*=\s*\S+\s+(\S+)")
POTCAR_ELEMENT = re.compile(r"^\s*VRHFIN\s*=\s*([A-Z][a-z]?)\s*:")
CSV_HEADER = (
    "Folder", "Bond", "Atom1", "Atom2", "Distance(Angstrom)", "CellX", "CellY", "CellZ",
    "EquivalentBonds", "ICOHP_up(eV)", "ICOHP_down(eV)", "ICOHP_total(eV)",
    "ChargeSpilling_up(%)", "ChargeSpilling_down(%)",
)


def detect_elements(directory):
    titles, symbols = [], []
    for line in vasp._lines(directory / "POTCAR"):
        match = POTCAR_ELEMENT.match(line)
        if match:
            symbols.append(match[1])
        match = POTCAR_TITLE.match(line)
        if match:
            element = ELEMENT.fullmatch(match[1])
            if element:
                titles.append(element[1])
    elements = symbols or titles
    if not elements:
        poscar = directory / "POSCAR"
        if not poscar.is_file():
            raise ValueError("Cannot identify elements; provide POTCAR or a POSCAR with species")
        elements = [match[1] for species in vasp.parse_geometry(poscar.read_text(encoding="utf-8")).species
                    if (match := ELEMENT.fullmatch(species))]
    if not elements:
        raise ValueError("Cannot identify elements; provide POTCAR or a POSCAR with species")
    return list(dict.fromkeys(elements))


def _single_line(value, label):
    if not value.strip() or any(char in value for char in "\r\n"):
        raise ValueError("{} must be a non-empty single line".format(label))
    return value.strip()


def initialize(directory, settings, args, *, allow_missing_structure=False):
    elements = []
    if not allow_missing_structure or any((directory / name).is_file() for name in ("POTCAR", "POSCAR")):
        elements = detect_elements(directory)
    start = args.start_energy if args.start_energy is not None else settings["cohp_start_energy"]
    end = args.end_energy if args.end_energy is not None else settings["cohp_end_energy"]
    width = args.smearing_width if args.smearing_width is not None else settings["gaussian_smearing_width"]
    start, end, width = (incar.real(value) for value in (start, end, width))
    if start >= end or width < 0:
        raise ValueError("The COHP energy range must increase and smearing must be non-negative")
    basis = _single_line(args.basis_set or settings["basis_set"], "basisSet")
    lines = ["! Elements: " + " ".join(elements)] if elements else []
    lines.extend([
        "COHPstartEnergy {:.12g}".format(start),
        "COHPendEnergy {:.12g}".format(end),
        "basisSet " + basis,
        "gaussianSmearingWidth {:.12g}".format(width),
    ])
    for basis_function in args.basis_function:
        basis_function = _single_line(basis_function, "basisFunctions")
        element, *orbitals = basis_function.split()
        if element not in elements or not orbitals:
            raise ValueError("Expected an element in the structure and its orbitals: " + basis_function)
        lines.append("basisFunctions " + basis_function)
    for pair in args.pair:
        match = re.fullmatch(r"([1-9]\d*)[-,:]([1-9]\d*)", pair)
        if not match:
            raise ValueError("Expected a 1-based atom pair such as 1-2: " + pair)
        lines.append("cohpBetween atom {} atom {}".format(*match.groups()))
    generator = args.cohp_generator
    if generator is None and not args.pair:
        generator = settings["cohp_generator"]
    if generator:
        lines.append("cohpGenerator " + _single_line(generator, "cohpGenerator"))
    atomic_text(directory / "lobsterin", "\n".join(lines), overwrite=args.force)


def init_batch(args, config):
    targets = vasp.discover(
        args.dirs, lambda directory: (directory / "POSCAR").is_file() or (directory / "POTCAR").is_file(),
        os.environ.get("SKIP_DIRS", config["vasp"]["skip_dirs"]),
    )
    if not targets:
        raise ValueError("No POSCAR or POTCAR found")
    failures = 0
    for directory in targets:
        try:
            initialize(directory, config["lobster"], args)
            print("Wrote {}".format(directory / "lobsterin"))
        except (OSError, ValueError) as error:
            failures += 1
            print("FAILED {}: {}".format(vasp._label(directory), error))
    return int(bool(failures))


def analyze_output(path):
    """Return the footer status and spilling percentages by spin channel."""
    finished = False
    fatal = False
    spilling = {}
    for line in vasp._lines(path):
        match = SPILLING.search(line)
        if match:
            spin = SPIN.search(line)
            index = {"up": 1, "down": 2, "1": 1, "2": 2}[spin[1].lower()] if spin else max(spilling, default=0) + 1
            try:
                spilling[index] = incar.real(match[1])
            except ValueError:
                pass
        finished |= bool(COMPLETION.search(line))
        fatal |= bool(FATAL.search(line))
    return finished and not fatal, spilling


def _failed_exit(directory):
    for line in vasp._lines(directory / "lobster.log"):
        match = PROCESS_EXIT.match(line)
        if match and int(match[1]):
            return True
    return False


def _report_spilling(directory, spilling):
    if not spilling:
        print("WARNING {}: charge spilling unavailable".format(vasp._label(directory)))
    for spin, value in sorted(spilling.items()):
        warning = "WARNING: " if value > 5 else ""
        print("{}{} spin {} abs. charge spilling: {:.6g}%".format(warning, vasp._label(directory), spin, value))


def run_batch(args, config):
    vasp.enter_submit_directory()
    targets = vasp.discover(
        args.dirs, lambda directory: (directory / "lobsterin").is_file(),
        os.environ.get("SKIP_DIRS", config["vasp"]["skip_dirs"]),
    )
    if not targets:
        raise ValueError("No lobsterin found. Generate inputs with vasp-batch lobster init.")
    env = os.environ.copy()
    threads = vasp.positive_int(env.get("OMP_NUM_THREADS") or env.get("SLURM_CPUS_PER_TASK")
                                or config["lobster"]["cpus_per_task"])
    env["OMP_NUM_THREADS"] = str(threads)
    force = not args.skip_done and (
        args.force or vasp.enabled(env.get("FORCE", "0")) or env.get("SKIP_DONE") == "0"
    )
    command = None
    succeeded = skipped = failed = 0
    identifier = run_id()
    for directory in targets:
        try:
            with file_lock(directory / ".lobster.lock"):
                output = directory / "lobsterout"
                finished, spilling = analyze_output(output)
                if finished and not force and not _failed_exit(directory):
                    skipped += 1
                    print("SKIP {} (completed)".format(vasp._label(directory)))
                    _report_spilling(directory, spilling)
                    continue
                if not vasp.nonempty(directory / "WAVECAR"):
                    raise ValueError("Missing or empty WAVECAR")
                if not vasp.nonempty(directory / "lobsterin"):
                    raise ValueError("Empty lobsterin")
                if command is None:
                    command = vasp.command_args(env.get("LOBSTER_CMD", config["lobster"]["command"]), env)
                for name in ("lobsterout", "lobster.log", "ICOHPLIST.lobster"):
                    path = directory / name
                    if path.exists():
                        path.replace(path.with_name(name + ".before_" + identifier))
                print("RUN {}".format(vasp._label(directory)), flush=True)
                with (directory / "lobster.log").open("wb") as log:
                    result = subprocess.run(command, cwd=str(directory), env=env, stdout=log, stderr=subprocess.STDOUT)
                    log.write("\n[vasp-batch] exit code: {}\n".format(result.returncode).encode("ascii"))
                finished, spilling = analyze_output(output)
                if spilling or finished:
                    _report_spilling(directory, spilling)
                if result.returncode or not finished:
                    raise ValueError("LOBSTER exit={}, completion footer={}".format(result.returncode, finished))
                succeeded += 1
        except (OSError, ValueError) as error:
            failed += 1
            print("FAILED {}: {}".format(vasp._label(directory), error))
    print("LOBSTER complete: succeeded={}, skipped={}, failed={}".format(succeeded, skipped, failed))
    print("Use vasp-batch lobster summary to collect ICOHP results.")
    return int(bool(failed or not (succeeded or skipped)))


def parse_icohplist(path):
    """Read separate spin tables and the newer paired spin columns."""
    bonds = {}
    spin = 1
    rows_in_table = False
    for line_number, line in enumerate(vasp._lines(path), 1):
        columns = line.split()
        if not columns:
            continue
        if not columns[0].isdigit():
            header = line.lower()
            if "distance" in header or ("spin" in header and not rows_in_table):
                marker = SPIN.search(line)
                if marker and not re.search(r"spin.*spin", header):
                    spin = 2 if marker[1].lower() in {"2", "down"} else 1
                elif rows_in_table:
                    spin += 1
                rows_in_table = False
            continue
        try:
            label, atom1, atom2 = columns[:3]
            distance = incar.real(columns[3])
            if len(columns) == 6:
                cell = ("", "", "")
                multiplicity = int(columns[5])
                values = {spin: incar.real(columns[4])}
            elif len(columns) in (8, 9):
                cell = tuple(int(value) for value in columns[4:7])
                multiplicity = 1
                values = {spin: incar.real(columns[7])}
                if len(columns) == 9:
                    values[2] = incar.real(columns[8])
            else:
                raise ValueError("unsupported column count")
        except (IndexError, ValueError) as error:
            raise ValueError("{} line {}: invalid ICOHP row ({})".format(path, line_number, error)) from error
        if any(channel not in (1, 2) for channel in values):
            raise ValueError("{} line {}: unexpected spin table".format(path, line_number))
        key = (label, atom1, atom2, distance, *cell, multiplicity)
        channels = bonds.setdefault(key, {})
        if channels.keys() & values.keys():
            raise ValueError("{} line {}: duplicate ICOHP row".format(path, line_number))
        channels.update(values)
        rows_in_table = True
    if not bonds:
        raise ValueError("No bond rows in {}".format(path))
    return bonds


def summary(args, config, *, allow_empty=False):
    targets = vasp.discover(
        args.dirs,
        lambda directory: any((directory / name).is_file() for name in ("ICOHPLIST.lobster", "lobsterin")),
        os.environ.get("SKIP_DIRS", config["vasp"]["skip_dirs"]),
    )
    rows = []
    failed = 0
    for directory in targets:
        try:
            bonds = parse_icohplist(directory / "ICOHPLIST.lobster")
        except (OSError, ValueError) as error:
            failed += 1
            print("WARNING {}: {}".format(vasp._label(directory), error))
            continue
        finished, spilling = analyze_output(directory / "lobsterout")
        if not finished or _failed_exit(directory):
            print("WARNING {}: LOBSTER completion could not be confirmed".format(vasp._label(directory)))
        for bond, values in bonds.items():
            rows.append((vasp._label(directory), *bond, values.get(1, ""), values.get(2, ""),
                         "{:.12g}".format(sum(values.values())), spilling.get(1, ""), spilling.get(2, "")))
    if not rows and not allow_empty:
        raise ValueError("No ICOHP rows found")
    write_csv(args.csv, CSV_HEADER, rows)
    print("Wrote {} ICOHP rows to {}".format(len(rows), args.csv))
    return int(bool(failed))
