"""Render and submit the packaged Slurm launchers."""

import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

from .config import atomic_text, config_path, local_config_path
from .vasp import command_args, positive_int


SOLVERS = {
    "vasp-batch": ("sub_vasp.sh", "vasp_batch", "vasp"),
    "vasp": ("vasp6.1.0.sh", "vasp", "vasp"),
    "vasp-coarse": ("vasp5.4.1.sh", "vasp_coarse", "vasp_coarse"),
    "vasp-vtst": ("vtst_vasp6.1.0.sh", "vasp_vtst", "vasp_vtst"),
    "lobster": ("sub_lobster.sh", "lobster_batch", "lobster"),
    "cp2k": ("cp2k.sh", "cp2k", "cp2k"),
    "gaussian": ("g16.sh", "test", "gaussian"),
    "gromacs": ("run_gmx.sh", "gmx_md", "gromacs"),
    "lammps": ("run_lammps_mpi.sh", "lmp_md", "lammps"),
    "raspa": ("run_raspa.sh", "raspa_gcmc", "raspa"),
}
VASP_ENV = {
    "INTEL_SETVARS": "intel_setvars", "VASP_BIN_DIR": "bin_dir",
    "VASP_MODULES": "modules", "VASP_CMD": "command",
    "VASP_USE_MACHINEFILE": "use_machinefile",
    "VASP_MACHINEFILE_FLAG": "machinefile_flag",
}
ENVIRONMENT = {
    "vasp": VASP_ENV,
    "vasp-coarse": VASP_ENV,
    "vasp-vtst": VASP_ENV,
    "vasp-batch": VASP_ENV,
    "lobster": {"LOBSTER_CMD": "command"},
    "cp2k": {
        "CP2K_MODULES": "modules", "CP2K_GCC_LIB_DIR": "gcc_lib_dir",
        "CP2K_INTEL_SETVARS": "intel_setvars", "CP2K_ROOT": "root", "CP2K_CMD": "command",
    },
    "gaussian": {"GAUSS_BIN": "command", "GAUSS_ROOT": "root"},
    "gromacs": {
        "GMX_MODULES": "modules", "GMXRC": "gmxrc", "GMX_CMD": "command",
        "DEFFNM": "deffnm", "CHECK_AVX512": "check_avx512",
    },
    "lammps": {
        "LAMMPS_MODULES": "modules", "LAMMPS_ROOT": "root", "LMP_CMD": "command",
        "CONDA_SH": "conda_sh", "CONDA_ENV": "conda_env", "INPUT": "input",
    },
    "raspa": {"RASPA_SETUP": "setup", "RASPA_DIR": "root", "RASPA_CMD": "command", "RASPA_INPUT": "input"},
}


def _directive(value):
    value = str(value)
    if not value or any(char in value for char in "\r\n\0"):
        raise ValueError("Slurm directive values must be non-empty and fit on one line")
    if re.fullmatch(r"[\w%.,:/+@-]+", value):
        return value
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _export(name, value):
    if any(char in value for char in "\r\n\0"):
        raise ValueError("{} must fit on one line".format(name))
    return "export {0}=${{{0}-{1}}}".format(name, shlex.quote(value))


def script_defaults(solver, config, vtst=False, coarse=False):
    _, job_name, section = SOLVERS[solver]
    settings = config["vasp_vtst" if vtst else ("vasp_coarse" if coarse else section)]
    slurm = config["slurm"]
    return {
        "job_name": settings.get("job_name", job_name),
        "nodes": settings.get("nodes", slurm["nodes"]),
        "ntasks": settings.get("ntasks", slurm["ntasks"]),
        "cpus_per_task": settings.get("cpus_per_task", slurm["cpus_per_task"]),
        "partition": settings.get("partition", slurm["partition"]),
        "time": settings.get("time") or slurm["time"],
    }


def generate(args, config, *, default_args=()):
    solver = args.solver
    filename, _, section = SOLVERS[solver]
    coarse = getattr(args, "coarse", False)
    if args.vtst and coarse:
        raise ValueError("--vtst and --coarse cannot be used together")
    if args.vtst:
        if solver != "vasp-batch":
            raise ValueError("--vtst is available for the vasp-batch solver")
        section = "vasp_vtst"
    if coarse:
        if solver != "vasp-batch":
            raise ValueError("--coarse is available for the vasp-batch solver")
        section = "vasp_coarse"
    if args.binary and solver not in ("vasp-batch", "vasp", "vasp-coarse", "vasp-vtst"):
        raise ValueError("--binary is available for VASP solvers")
    settings = config[section]
    slurm = config["slurm"]
    defaults = script_defaults(solver, config, args.vtst, coarse)
    nodes = positive_int(args.nodes or defaults["nodes"])
    ntasks = positive_int(args.ntasks or defaults["ntasks"])
    threads = positive_int(args.cpus_per_task or defaults["cpus_per_task"])
    per_node = args.ntasks_per_node or (ntasks if nodes == 1 else None)
    if per_node and per_node * nodes < ntasks:
        raise ValueError("--ntasks-per-node times --nodes must cover --ntasks")
    directives = {
        "job-name": args.job_name or defaults["job_name"],
        "nodes": nodes,
        "ntasks": ntasks,
        "ntasks-per-node": per_node,
        "cpus-per-task": threads,
        "partition": args.partition if args.partition is not None else defaults["partition"],
        "time": args.time or defaults["time"],
        "output": args.stdout if args.stdout is not None else settings.get("output", slurm["output"]),
        "error": args.stderr if args.stderr is not None else settings.get("error", slurm["error"]),
        "account": args.account,
    }
    path = Path(__file__).resolve().parent / "templates" / "slurm" / filename
    shebang, *body = path.read_text(encoding="utf-8").splitlines()
    lines = [shebang] + [
        "#SBATCH --{}={}".format(key, _directive(value)) for key, value in directives.items() if value
    ]
    values = {name: settings.get(key, "") for name, key in ENVIRONMENT[solver].items()}
    if solver not in ("lobster", "gaussian", "raspa"):
        values["MPI_CMD"] = slurm["mpi_cmd"]
    if solver in ("vasp-batch", "lobster"):
        active_config = config_path(args.config)
        if args.config or os.environ.get("VASP_BATCH_CONFIG") or active_config == local_config_path():
            values["VASP_BATCH_CONFIG"] = str(active_config.resolve())
    if solver not in ("gaussian", "raspa"):
        # Give direct execution the same default rank count as submission.
        values["SLURM_NTASKS"] = str(ntasks)
    if solver == "lobster":
        values["SLURM_CPUS_PER_TASK"] = str(threads)
    if solver == "vasp-batch":
        values["VTST_MODE"] = "1" if args.vtst else "0"
        values["COARSE_MODE"] = "1" if coarse else "0"
        values["SKIP_DIRS"] = config["vasp"]["skip_dirs"]
    if args.binary:
        values["VASP_CMD"] = args.binary
    lines.append("")
    lines.extend(_export(name, value) for name, value in values.items())
    if args.input is not None:
        default_args = (args.input,)
    if default_args:
        if any(char in value for value in default_args for char in "\r\n\0"):
            raise ValueError("--input must fit on one line")
        lines.extend([
            "if (( $# == 0 )); then",
            "    set -- {}".format(" ".join(shlex.quote(value) for value in default_args)),
            "fi",
        ])
    lines.append("")
    payload = "\n".join(line for line in body if not line.startswith("#SBATCH")).lstrip("\n")
    lines.append(payload)
    return "\n".join(lines).rstrip() + "\n"


def script_action(args, config):
    script = generate(args, config)
    if args.output:
        atomic_text(args.output, script, mode=0o755)
        print("Wrote {}".format(args.output))
    if args.script_action == "generate" or args.dry_run:
        if not args.output:
            if hasattr(sys.stdout, "buffer"):
                sys.stdout.flush()
                sys.stdout.buffer.write(script.encode("utf-8"))
            else:
                print(script, end="")
        return 0
    env = os.environ.copy()
    command = command_args(env.get("SBATCH_CMD", config["slurm"]["sbatch"]), env)
    if args.output:
        return subprocess.run(command + [str(Path(args.output).resolve())], env=env).returncode
    return subprocess.run(command, input=script.encode("utf-8"), env=env).returncode
