"""INCAR templates, format-preserving edits, and input validation."""

import math
import re
from pathlib import Path

from .config import atomic_text


TEMPLATES = ("cell", "coarse", "dimer", "dos", "freq", "icohp", "neb", "opt", "single")
ASSIGNMENT = re.compile(r"^(\s*)([A-Za-z][A-Za-z0-9_]*)(\s*=\s*)(.*?)([ \t]*)$")
INTEGER_TAGS = ("IBRION", "ICHARG", "IMAGES", "ISMEAR", "KPAR", "NCORE", "NELM", "NSW")
REAL_TAGS = ("KSPACING", "POTIM")
NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[EDed][+-]?[0-9]+)?"
TOKENS = re.compile(r"""(?:"[^"]*"|'[^']*'|[^;!#'"]+|['"])*([;!#]|$)""")


def read_template(name):
    if name not in TEMPLATES:
        raise ValueError("Unknown INCAR template: {}".format(name))
    package = Path(__file__).resolve().parent
    source = package / "templates" / "incar" / name
    if not source.is_file() and len(package.parents) >= 2:
        source = package.parents[1] / "INCAR" / name
    return source.read_text(encoding="utf-8")


def segments(line):
    """Yield assignments or free text, followed by their separator."""
    pos = 0
    while pos < len(line):
        match = TOKENS.match(line, pos)
        separator = match[1]
        if separator in ("!", "#"):
            yield line[pos:match.start(1)], line[match.start(1):]
            break
        yield line[pos:match.start(1)], separator
        pos = match.end()


def parse(text):
    tags = {}
    for line in text.splitlines():
        for segment, separator in segments(line):
            match = ASSIGNMENT.fullmatch(segment)
            if match:
                tags[match[2].upper()] = match[4].strip()
    return tags


def load(path):
    path = Path(path)
    if not path.is_file():
        return {}
    try:
        return parse(path.read_text(encoding="utf-8", errors="replace"))
    except FileNotFoundError:
        return {}


def update(text, overrides):
    remaining = set(overrides)
    lines = []
    for line in text.splitlines():
        parts = []
        for segment, separator in segments(line):
            match = ASSIGNMENT.fullmatch(segment)
            if match and match[2].upper() in overrides:
                key = match[2].upper()
                remaining.discard(key)
                segment = match[1] + match[2] + match[3] + overrides[key] + match[5]
            parts.extend((segment, separator))
        lines.append("".join(parts))
    lines.extend("{} = {}".format(key, value) for key, value in overrides.items() if key in remaining)
    return "\n".join(lines) + "\n"


def parse_overrides(assignments):
    overrides = {}
    for assignment in assignments:
        match = ASSIGNMENT.fullmatch(assignment)
        if not match or not match[4].strip():
            raise ValueError("Expected KEY=VALUE: {}".format(assignment))
        value = match[4].strip()
        if any(separator for _, separator in segments(value)) or any(c in value for c in "\r\n"):
            raise ValueError("Use one assignment per --set value: {}".format(assignment))
        overrides[match[2].upper()] = value
    return overrides


def integer(tags, key, default=0):
    try:
        return int(tags.get(key, default))
    except (ValueError, TypeError):
        return default


def real(value):
    if not re.fullmatch(NUMBER, str(value)):
        raise ValueError("Expected a real number: {}".format(value))
    result = float(value.replace("D", "E").replace("d", "e")) if isinstance(value, str) else float(value)
    if not math.isfinite(result):
        raise ValueError("Non-finite number: {}".format(value))
    return result


def has_kspacing(tags):
    try:
        return real(tags.get("KSPACING", "")) > 0
    except ValueError:
        return False


def task_layout(tags, ntasks):
    for key in ("IMAGES", "KPAR"):
        groups = max(1, integer(tags, key, 1))
        if ntasks % groups:
            return None, "{} does not divide {} MPI ranks".format(key + "=" + str(groups), ntasks)
        ntasks //= groups
    return ntasks, None


def adapt_ncore(text, ntasks, explicit=False):
    tags = parse(text)
    effective, issue = task_layout(tags, ntasks)
    if issue:
        return text, []
    previous = integer(tags, "NCORE", 1)
    if explicit or "NCORE" not in tags or (previous > 0 and effective % previous == 0):
        return text, []
    target = max(1, min(previous, effective))
    # Keep the largest divisor that does not exceed the requested value.
    replacement = max(
        divisor for candidate in range(1, math.isqrt(effective) + 1)
        if effective % candidate == 0
        for divisor in (candidate, effective // candidate) if divisor <= target
    )
    return update(text, {"NCORE": str(replacement)}), [
        "Adjusted NCORE from {} to {} for {} MPI ranks per group".format(previous, replacement, effective)
    ]


def validate(tags, directory, ntasks=None):
    warnings = []
    for key in INTEGER_TAGS:
        if key in tags and not re.fullmatch(r"[+-]?[0-9]+", tags[key]):
            warnings.append("{} must be an integer".format(key))
    for key in ("NELM", "NCORE", "KPAR"):
        if key in tags and integer(tags, key, 1) <= 0:
            warnings.append("{} must be positive".format(key))
    if "IMAGES" in tags and integer(tags, "IMAGES") < 0:
        warnings.append("IMAGES cannot be negative")
    for key in REAL_TAGS:
        if key in tags:
            try:
                value = real(tags[key])
                if key == "KSPACING" and value <= 0:
                    warnings.append("KSPACING must be positive")
                if key == "POTIM" and value == 0 and integer(tags, "IBRION", -1) != 3:
                    warnings.append("POTIM=0 requires the VTST optimizer with IBRION=3")
            except ValueError:
                warnings.append("{} must be a finite number".format(key))
    if integer(tags, "ICHARG") == 11:
        images = max(0, integer(tags, "IMAGES"))
        for i in range(1, images + 1) if images else [None]:
            charge = Path(directory) / ("{:02d}/CHGCAR".format(i) if i is not None else "CHGCAR")
            if not charge.is_file() or not charge.stat().st_size:
                warnings.append("ICHARG=11 requires a non-empty {}".format(charge.relative_to(directory)))
    if integer(tags, "ISMEAR") == -5:
        warnings.append("ISMEAR=-5 requires a Gamma-centered mesh and at least 4 usable k-points")
        if not (Path(directory) / "KPOINTS").is_file() and (
            tags.get("KGAMMA", "").strip(".").upper() in {"F", "FALSE"}
        ):
            warnings.append("KGAMMA is false for the automatic tetrahedron mesh")
    if ntasks is not None:
        effective, issue = task_layout(tags, ntasks)
        ncore = integer(tags, "NCORE", 1)
        if issue:
            warnings.append(issue)
        elif ncore > 0 and effective % ncore:
            warnings.append("NCORE={} does not divide {} MPI ranks per group".format(ncore, effective))
    return warnings


def apply(directory, template=None, assignments=(), ntasks=None, ncore=None, force=False):
    directory = Path(directory)
    path = directory / "INCAR"
    replacing = template is not None
    if replacing and path.exists() and not force:
        raise FileExistsError("INCAR already exists in {}; use --force to replace it".format(directory))
    text = read_template(template) if replacing else path.read_text(encoding="utf-8")
    overrides = parse_overrides(assignments)
    if ncore is not None:
        overrides["NCORE"] = str(ncore)
    if overrides:
        text = update(text, overrides)
    notes = []
    if ntasks is not None:
        text, notes = adapt_ncore(text, ntasks, "NCORE" in overrides)
    directory.mkdir(parents=True, exist_ok=True)
    warnings = validate(parse(text), directory, ntasks)
    atomic_text(path, text, overwrite=not replacing or force)
    return notes + warnings
