"""Command-line interface for vasp-batch."""

import argparse
import configparser
import os
import subprocess
import sys
from pathlib import Path

from . import __version__, config, doctor, incar, lobster, slurm, vasp


def _positive(value):
    try:
        return vasp.positive_int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _config_option(parser):
    parser.add_argument("--config", metavar="FILE", default=argparse.SUPPRESS,
                        help="use this INI configuration file")


def _subparser(group, name, help_text):
    parser = group.add_parser(name, help=help_text, description=help_text)
    _config_option(parser)
    return parser


def _directory_args(parser):
    parser.add_argument("dirs", nargs="*", metavar="DIR", help="calculation or parent directories (default: .)")


def _incar_args(parser, template_required=False):
    _directory_args(parser)
    parser.add_argument("--type", choices=incar.TEMPLATES, required=template_required,
                        help="apply a packaged template")
    parser.add_argument("--set", dest="sets", metavar="KEY=VALUE", nargs="+", action="append", default=[],
                        help="override one or more INCAR tags (repeatable)")
    parser.add_argument("--ntasks", type=_positive, help="adapt the template NCORE to this MPI allocation")
    parser.add_argument("--ncore", type=_positive, help="explicit NCORE override")
    parser.add_argument("--force", action="store_true", help="replace an existing INCAR when applying a template")


def _script_args(parser):
    parser.add_argument("solver", choices=tuple(slurm.SOLVERS))
    parser.add_argument("--output", type=Path, metavar="FILE", help="write the generated launch script")
    parser.add_argument("--ntasks", type=_positive, help="Slurm MPI rank count")
    parser.add_argument("--nodes", type=_positive, help="Slurm node count")
    parser.add_argument("--ntasks-per-node", type=_positive, help="Slurm rank count per node")
    parser.add_argument("--cpus-per-task", type=_positive, help="Slurm CPU count per rank")
    parser.add_argument("--partition", metavar="NAME")
    parser.add_argument("--job-name", metavar="NAME")
    parser.add_argument("--time", metavar="LIMIT")
    parser.add_argument("--account", metavar="NAME")
    parser.add_argument("--input", metavar="FILE", help="default solver input, prefix or calculation directory")
    parser.add_argument("--stdout", metavar="PATTERN", help="Slurm stdout path pattern")
    parser.add_argument("--stderr", metavar="PATTERN", help="Slurm stderr path pattern")
    parser.add_argument("--binary", choices=vasp.BINARIES, help="VASP binary override")
    parser.add_argument("--vtst", action="store_true", help="use VTST with the vasp-batch solver")
    parser.add_argument("--coarse", action="store_true", help="use the coarse VASP 5.4.1 environment with the vasp-batch solver")
    parser.add_argument("--dry-run", action="store_true", help="generate the script without invoking sbatch")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="vasp-batch", description="VASP and LOBSTER batch workflows and Slurm launchers for Linux HPC."
    )
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    _config_option(parser)
    parser.add_argument("-t", "--task", metavar="CODE",
                        help="run a numbered menu task directly (e.g. 11, 12, 31, 33)")
    commands = parser.add_subparsers(dest="command", required=False, metavar="COMMAND")
    _subparser(commands, "menu", "Open the interactive numbered menu")

    init = _subparser(commands, "init", "Create INCAR files from a template")
    _incar_args(init, template_required=True)
    init.set_defaults(handler=_apply)

    incar_cli = _subparser(commands, "incar", "List, inspect, apply, or validate INCAR templates")
    actions = incar_cli.add_subparsers(dest="incar_action", required=True)
    _subparser(actions, "list", "List the available templates").set_defaults(handler=_templates)
    show = _subparser(actions, "show", "Print an INCAR template")
    show.add_argument("template", choices=incar.TEMPLATES)
    show.set_defaults(handler=_show_template)
    apply = _subparser(actions, "apply", "Apply a template or edit an existing INCAR")
    _incar_args(apply)
    apply.set_defaults(handler=_apply)
    check = _subparser(actions, "check", "Check existing INCAR files")
    _directory_args(check)
    check.add_argument("--ntasks", type=_positive, help="also check MPI group and NCORE divisibility")
    check.set_defaults(handler=_check)

    run = _subparser(commands, "run", "Run VASP calculations and write result.csv")
    _directory_args(run)
    run.add_argument("--binary", choices=vasp.BINARIES)
    run.add_argument("--vtst", action="store_true", help="use the configured VTST environment")
    run.add_argument("--coarse", action="store_true", help="use the configured coarse VASP 5.4.1 environment")
    run.add_argument("--ntasks", type=_positive, help="number of MPI ranks")
    run.add_argument("--force", action="store_true", help="rerun jobs that already converged")
    run.add_argument("--force-restart", action="store_true", help="permit a validated restart for static/frequency jobs")
    run.add_argument("--restart-endpoints", action="store_true", help="permit validated restarts of NEB endpoints")
    run.add_argument("--dry-run", action="store_true", help="check inputs and calculate a run plan without writing files")
    run.add_argument("--fail-fast", action="store_true", help="stop on the first failed or unconverged calculation")
    run.add_argument("--local", action="store_true", help="allow execution without a Slurm allocation")
    run.add_argument("--result", type=Path, default=Path("result.csv"), metavar="CSV")
    run.set_defaults(handler=vasp.run_batch)

    status = _subparser(commands, "status", "Inspect VASP outputs without launching a calculation")
    _directory_args(status)
    status.add_argument("--csv", type=Path, metavar="FILE")
    status.set_defaults(handler=_status)

    extract = _subparser(commands, "extract", "Extract completed CONTCARs as .vasp structures")
    _directory_args(extract)
    extract.add_argument("--output", type=Path, default=Path("CONTCARs"), metavar="DIR",
                         help="destination directory (default: CONTCARs)")
    extract.set_defaults(handler=_extract)

    lobster_cli = _subparser(commands, "lobster", "Prepare, run, or summarize LOBSTER")
    actions = lobster_cli.add_subparsers(dest="lobster_action", required=True)
    lobster_init = _subparser(actions, "init", "Generate lobsterin")
    _directory_args(lobster_init)
    lobster_init.add_argument("--start-energy", "--cohp-start-energy")
    lobster_init.add_argument("--end-energy", "--cohp-end-energy")
    lobster_init.add_argument("--basis-set")
    lobster_init.add_argument("--smearing-width", "--gaussian-smearing-width")
    lobster_init.add_argument("--basis-function", action="append", default=[], metavar="ELEMENT ORBITALS")
    lobster_init.add_argument("--pair", action="append", default=[], metavar="I-J", help="1-based atom pair (repeatable)")
    lobster_init.add_argument("--cohp-generator", metavar="SPEC")
    lobster_init.add_argument("--force", action="store_true")
    lobster_init.set_defaults(handler=lobster.init_batch)
    lobster_run = _subparser(actions, "run", "Run LOBSTER in calculation directories")
    _directory_args(lobster_run)
    flags = lobster_run.add_mutually_exclusive_group()
    flags.add_argument("--force", "-f", action="store_true", help="rerun completed calculations")
    flags.add_argument("--skip-done", action="store_true", help="skip completed calculations (default)")
    lobster_run.set_defaults(handler=lobster.run_batch)
    summary = _subparser(actions, "summary", "Collect ICOHP bonds and spin-resolved spilling into a CSV")
    _directory_args(summary)
    summary.add_argument("--csv", "--output", type=Path, default=Path("icohp_summary.csv"), metavar="FILE")
    summary.set_defaults(handler=lobster.summary)

    script = _subparser(commands, "script", "List, generate, or submit Slurm launch scripts")
    actions = script.add_subparsers(dest="script_action", required=True)
    _subparser(actions, "list", "List the supported solvers").set_defaults(handler=_solvers)
    for action, description in (("generate", "Generate a Slurm script"), ("submit", "Submit a Slurm job")):
        operation = _subparser(actions, action, description)
        _script_args(operation)
        operation.set_defaults(handler=slurm.script_action)

    config_cli = _subparser(commands, "config", "Inspect or update the configuration")
    actions = config_cli.add_subparsers(dest="config_action", required=True)
    _subparser(actions, "path", "Print the configuration path").set_defaults(handler=_config_path)
    _subparser(actions, "show", "Print the effective configuration").set_defaults(handler=_config_show)
    config_init = _subparser(actions, "init", "Write the default configuration")
    config_init.add_argument("--force", action="store_true", help="replace existing settings")
    config_init.add_argument("--local", action="store_true", help="write ./vasp-batch.ini")
    config_init.set_defaults(handler=_config_init)
    config_set = _subparser(actions, "set", "Set a configuration value (SECTION KEY VALUE or SECTION.KEY VALUE)")
    config_set.add_argument("setting", nargs="+", metavar="SETTING")
    config_set.set_defaults(handler=_config_set)

    diagnosis = _subparser(commands, "doctor", "Check a repository or calculation workspace")
    diagnosis.add_argument("path", nargs="?", default=".")
    diagnosis.add_argument("--ntasks", type=_positive)
    diagnosis.set_defaults(handler=_doctor)
    return parser


def _templates(args, settings):
    print(*incar.TEMPLATES, sep="\n")
    return 0


def _show_template(args, settings):
    print(incar.read_template(args.template), end="")
    return 0


def _solvers(args, settings):
    print(*slurm.SOLVERS, sep="\n")
    return 0


def _apply(args, settings):
    assignments = [item for group in args.sets for item in group]
    failures = 0
    for directory in args.dirs or ["."]:
        try:
            warnings = incar.apply(directory, args.type, assignments, args.ntasks, args.ncore, args.force)
            print("Wrote {}".format(Path(directory) / "INCAR"))
            for warning in warnings:
                print("WARNING: {}".format(warning))
        except (OSError, ValueError) as error:
            print("ERROR: {}".format(error), file=sys.stderr)
            failures += 1
    return int(bool(failures))


def _check(args, settings):
    failures = 0
    for target in args.dirs or ["."]:
        path = Path(target)
        if path.is_dir():
            path /= "INCAR"
        if not path.is_file():
            print("ERROR: no INCAR at {}".format(path), file=sys.stderr)
            failures += 1
            continue
        tags = incar.load(path)
        if not tags:
            print("ERROR: {} contains no INCAR assignments".format(path), file=sys.stderr)
            failures += 1
            continue
        warnings = incar.validate(tags, path.parent, args.ntasks)
        if not warnings:
            print("OK {}".format(path))
        for warning in warnings:
            print("WARNING {}: {}".format(path, warning))
    return int(bool(failures))


def _status(args, settings):
    return vasp.status_report(args.dirs, os.environ.get("SKIP_DIRS", settings["vasp"]["skip_dirs"]), args.csv)


def _extract(args, settings):
    return vasp.extract_contcars(args.dirs, output_dir=args.output,
                                 skip_dirs=os.environ.get("SKIP_DIRS", settings["vasp"]["skip_dirs"]))


def _config_path(args, settings):
    print(config.config_path(args.config))
    return 0


def _config_show(args, settings):
    settings.write(sys.stdout)
    return 0


def _config_init(args, settings):
    path = config.local_config_path() if args.local else config.config_path(args.config)
    created = config.init_config(path, args.force)
    print("{} {}".format("Wrote" if created else "Kept", path))
    return 0


def _config_set(args, settings):
    values = args.setting
    if len(values) == 1 and "=" in values[0]:
        values = values[0].split("=", 1)
    if len(values) == 2 and "." in values[0]:
        values = [*values[0].split(".", 1), values[1]]
    if len(values) != 3:
        raise ValueError("Use config set SECTION KEY VALUE or config set SECTION.KEY VALUE")
    section, key, value = values
    config.set_config(section.lower(), key.lower(), value, args.config)
    print("Updated [{}] {}".format(section, key))
    return 0


def _doctor(args, settings):
    return doctor.inspect(args.path, settings, args.ntasks)


def main(argv=None):
    args = build_parser().parse_args(argv)
    args.config = getattr(args, "config", None)
    if args.command in (None, "menu"):
        from . import menu

        if args.command is None and getattr(args, "task", None):
            return menu.run_task(args.task, args.config)
        return menu.run_menu(args.config)
    try:
        handlers_without_config = {_config_path, _config_init, _config_set, _templates, _show_template, _solvers}
        settings = None if args.handler in handlers_without_config else config.load_config(args.config)
        return args.handler(args, settings)
    except (OSError, ValueError, configparser.Error, subprocess.SubprocessError) as error:
        print("ERROR: {}".format(error), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrupted", file=sys.stderr)
        return 130
