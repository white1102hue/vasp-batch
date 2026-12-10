#!/bin/bash
#SBATCH --job-name=vasp
#SBATCH --nodes=1
#SBATCH --ntasks=28
#SBATCH --ntasks-per-node=28
#SBATCH --cpus-per-task=1
#SBATCH --partition=normal,normal1,normal2,normal3,normal4
#SBATCH --output=%j.out
#SBATCH --error=%j.err

cd -- "${SLURM_SUBMIT_DIR:-$PWD}" || exit 2
NPROCS="${SLURM_NTASKS:-${SLURM_NPROCS:-28}}"
MPI_CMD=${MPI_CMD:-mpirun}

module_list="${VASP_MODULES-}"
if [[ -n "$module_list" ]]; then
    if ! type module >/dev/null 2>&1; then
        echo "ERROR: module command unavailable (requested: $module_list)." >&2
        exit 2
    fi
    read -r -a requested_modules <<< "$module_list"
    module purge && module load "${requested_modules[@]}" || exit 2
fi
INTEL_SETVARS=${INTEL_SETVARS-/data/app/intel2022.3.1/setvars.sh}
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
VASP_BIN_DIR=${VASP_BIN_DIR-/data/app/vasp.6.1.0/bin}
if [[ -n "$VASP_BIN_DIR" ]]; then
    export PATH="$VASP_BIN_DIR:$PATH"
fi
VASP_CMD=${VASP_CMD:-vasp_std}
if ! command -v "$VASP_CMD" >/dev/null 2>&1; then
    echo "ERROR: VASP executable not found: $VASP_CMD" >&2
    exit 127
fi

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
exec "$MPI_CMD" -np "$NPROCS" "$VASP_CMD" "$@"
