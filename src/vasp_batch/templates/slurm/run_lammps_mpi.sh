#!/bin/bash -l
#SBATCH --job-name=lmp_md
#SBATCH --nodes=1
#SBATCH --ntasks=28
#SBATCH --ntasks-per-node=28
#SBATCH --cpus-per-task=1
#SBATCH --partition=normal,normal1,normal2,normal3,normal4
#SBATCH --output=%j.out
#SBATCH --error=%j.err

set -euo pipefail
cd -- "${SLURM_SUBMIT_DIR:-$PWD}" || exit 2
INPUT=${1:-${INPUT:-in.lammps}}
if [[ ! -f "$INPUT" ]]; then
    echo "ERROR: LAMMPS input file not found: $INPUT" >&2
    exit 2
fi

module_list="${LAMMPS_MODULES-gcc/13.2.0 openmpi/4.1.6-gcc13.2.0}"
if [[ -n "$module_list" ]]; then
    if ! type module >/dev/null 2>&1; then
        echo "ERROR: module command unavailable (requested: $module_list)." >&2
        exit 2
    fi
    read -r -a requested_modules <<< "$module_list"
    module purge && module load "${requested_modules[@]}" || exit 2
fi
root=${LAMMPS_ROOT-$HOME/software/LAMMPS-22Jul2025_update6}
lammps=${LMP_CMD:-${root:+$root/install/bin/}lmp_mpi}
conda_setup=${CONDA_SH-$HOME/miniconda3/etc/profile.d/conda.sh}
if [[ -n "$conda_setup" ]]; then
    set +u
    if [[ ! -r "$conda_setup" ]] || ! source "$conda_setup" || ! conda activate "${CONDA_ENV:-ase}"; then
        echo "ERROR: could not activate the LAMMPS Conda environment." >&2
        exit 2
    fi
    set -u
fi
if [[ -n "$root" ]]; then
    export LD_LIBRARY_PATH="$root/install/lib64${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi
if ! command -v "$lammps" >/dev/null 2>&1; then
    echo "ERROR: LAMMPS executable not found: $lammps" >&2
    exit 127
fi
NPROCS="${SLURM_NTASKS:-28}"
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
exec "$MPI_CMD" -np "$NPROCS" --bind-to none "$lammps" -in "$INPUT"
