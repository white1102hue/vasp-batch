#!/bin/bash -l
#SBATCH --job-name=gmx_md
#SBATCH --nodes=1
#SBATCH --ntasks=28
#SBATCH --ntasks-per-node=28
#SBATCH --cpus-per-task=1
#SBATCH --partition=normal,normal1,normal2,normal3,normal4
#SBATCH --output=%j.out
#SBATCH --error=%j.err

cd -- "${SLURM_SUBMIT_DIR:-$PWD}" || exit 2
DEFFNM=${1:-${DEFFNM:-md}}
DEFFNM=${DEFFNM%.tpr}
if [[ ! -s "$DEFFNM.tpr" ]]; then
    echo "ERROR: missing or empty $DEFFNM.tpr" >&2
    exit 2
fi

module_list="${GMX_MODULES-gcc/13.2.0 openmpi/4.1.6-gcc13.2.0}"
if [[ -n "$module_list" ]]; then
    if ! type module >/dev/null 2>&1; then
        echo "ERROR: module command unavailable (requested: $module_list)." >&2
        exit 2
    fi
    read -r -a requested_modules <<< "$module_list"
    module purge && module load "${requested_modules[@]}" || exit 2
fi
gmxrc=${GMXRC-$HOME/software/GROMACS-2026.4/install/bin/GMXRC}
if [[ -n "$gmxrc" ]]; then
    if [[ ! -r "$gmxrc" ]] || ! source "$gmxrc"; then
        echo "ERROR: could not load GROMACS environment: $gmxrc" >&2
        exit 2
    fi
fi
GMX_CMD=${GMX_CMD:-gmx_mpi}
if ! command -v "$GMX_CMD" >/dev/null 2>&1; then
    echo "ERROR: GROMACS executable not found: $GMX_CMD" >&2
    exit 127
fi
case "${CHECK_AVX512:-yes}" in
    1|yes|true|on)
        flags=$(awk '/^flags[[:space:]]*:/ { print; exit }' /proc/cpuinfo)
        for flag in avx2 fma bmi bmi2 avx512f avx512cd avx512dq avx512bw avx512vl; do
            if [[ " $flags " != *" $flag "* ]]; then
                echo "ERROR: CPU lacks $flag (required by the cluster AVX-512 build)." >&2
                exit 2
            fi
        done
        ;;
esac

NPROCS="${SLURM_NTASKS:-${SLURM_NPROCS:-28}}"
MPI_CMD=${MPI_CMD:-mpirun}
export OMP_NUM_THREADS=1
if [[ ! "$NPROCS" =~ ^[0-9]+$ || ! "$NPROCS" =~ [1-9] ]]; then
    echo "ERROR: invalid MPI task count '$NPROCS'." >&2
    exit 2
fi
if ! command -v "$MPI_CMD" >/dev/null 2>&1; then
    echo "ERROR: MPI launcher not found: $MPI_CMD" >&2
    exit 127
fi
export OMP_DYNAMIC=FALSE
exec "$MPI_CMD" -np "$NPROCS" --bind-to none "$GMX_CMD" mdrun \
    -deffnm "$DEFFNM" -ntomp "$OMP_NUM_THREADS" -pin on
