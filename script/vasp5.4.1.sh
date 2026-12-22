#!/bin/bash
#SBATCH --job-name=vasp_coarse
#SBATCH --nodes=1
#SBATCH --ntasks=14
#SBATCH --ntasks-per-node=14
#SBATCH --cpus-per-task=1
#SBATCH --partition=n28-5120
#SBATCH --error=%J.stderr
#SBATCH --output=%J.stdout

cd -- "${SLURM_SUBMIT_DIR:-$PWD}" || exit 2
echo "--------------------------------------------------------"
echo "  JOBID: ${SLURM_JOB_ID:-local}"
echo "  The job was started at $(date)"
echo "  The job was running at ${SLURM_JOB_NODELIST:-localhost} "

NPROCS="${SLURM_NTASKS:-${SLURM_NPROCS:-14}}"
MPI_CMD=${MPI_CMD:-mpirun}
VASP_USE_MACHINEFILE=${VASP_USE_MACHINEFILE-yes}
VASP_MACHINEFILE_FLAG=${VASP_MACHINEFILE_FLAG--machinefile}
use_machinefile=0
case "${VASP_USE_MACHINEFILE,,}" in
    1|yes|true|on) use_machinefile=1 ;;
esac

module_list="${VASP_MODULES-openmpi/1.8.8-intel2015u3}"
if [[ -n "$module_list" ]]; then
    if ! type module >/dev/null 2>&1; then
        echo "ERROR: module command unavailable (requested: $module_list)." >&2
        exit 2
    fi
    read -r -a requested_modules <<< "$module_list"
    module load "${requested_modules[@]}" || exit 2
fi
INTEL_SETVARS=${INTEL_SETVARS-}
if [[ -n "$INTEL_SETVARS" ]]; then
    intel_log=$(mktemp 2>/dev/null) || intel_log=/dev/null
    if [[ ! -r "$INTEL_SETVARS" ]] || ! source "$INTEL_SETVARS" >"$intel_log" 2>&1; then
        if [[ "$intel_log" != /dev/null ]]; then
            cat -- "$intel_log" >&2
            rm -f -- "$intel_log"
        fi
        echo "ERROR: could not load Intel environment: $INTEL_SETVARS" >&2
        exit 2
    fi
    if [[ "$intel_log" != /dev/null ]]; then
        rm -f -- "$intel_log"
    fi
fi
VASP_BIN_DIR=${VASP_BIN_DIR-/apps/vasp/5.4.1}
if [[ -n "$VASP_BIN_DIR" ]]; then
    export PATH="$VASP_BIN_DIR:$PATH"
fi
VASP_CMD=${VASP_CMD:-vasp_std}
VASP_EXE=$(command -v "$VASP_CMD") || {
    echo "ERROR: VASP executable not found: $VASP_CMD" >&2
    exit 127
}

export OMP_NUM_THREADS=1
if [[ ! "$NPROCS" =~ ^[0-9]+$ || ! "$NPROCS" =~ [1-9] ]]; then
    echo "ERROR: invalid MPI task count '$NPROCS'." >&2
    exit 2
fi
if ! command -v "$MPI_CMD" >/dev/null 2>&1; then
    echo "ERROR: MPI launcher not found: $MPI_CMD" >&2
    exit 127
fi
export MKL_NUM_THREADS=1
ulimit -s unlimited 2>/dev/null || echo "WARNING: could not raise stack limit." >&2
ulimit -l unlimited 2>/dev/null || echo "WARNING: could not raise locked-memory limit." >&2

status=0
if (( use_machinefile )) && [[ -n "${SLURM_JOB_ID:-}" ]] && command -v srun >/dev/null 2>&1; then
    nodefile="nodefile.${SLURM_JOB_ID}"
    trap 'rm -f -- "$nodefile"' EXIT
    srun hostname | sort > "$nodefile" || exit 2
    "$MPI_CMD" -n "$NPROCS" "$VASP_MACHINEFILE_FLAG" "$nodefile" "$VASP_EXE" "$@" > vasp.out 2>&1 || status=$?
    rm -f -- "$nodefile"
    trap - EXIT
else
    "$MPI_CMD" -n "$NPROCS" "$VASP_EXE" "$@" > vasp.out 2>&1 || status=$?
fi

echo "  The job was finished at $(date)"
echo "--------------------------------------------------------"
exit "$status"
