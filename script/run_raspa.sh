#!/bin/bash -l
#SBATCH --job-name=raspa_gcmc
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --ntasks-per-node=1
#SBATCH --cpus-per-task=1
#SBATCH --partition=normal,normal1,normal2,normal3,normal4
#SBATCH --output=%j.out
#SBATCH --error=%j.err

cd -- "${SLURM_SUBMIT_DIR:-$PWD}" || exit 2
input=${1:-${RASPA_INPUT:-simulation.input}}
if [[ ! -f "$input" ]]; then
    echo "ERROR: RASPA input file not found: $input" >&2
    exit 2
fi
if type module >/dev/null 2>&1; then
    module purge || exit 2
fi
raspa_setup=${RASPA_SETUP-$HOME/software/RASPA2/load_raspa2.sh}
if [[ -n "$raspa_setup" ]]; then
    if [[ ! -r "$raspa_setup" ]] || ! source "$raspa_setup"; then
        echo "ERROR: could not load RASPA environment: $raspa_setup" >&2
        exit 2
    fi
fi
export RASPA_DIR="${RASPA_DIR:-}"
if [[ -z "${RASPA_DIR:-}" || ! -d "$RASPA_DIR/share/raspa/forcefield" ||
      ! -d "$RASPA_DIR/share/raspa/molecules" ]]; then
    echo "ERROR: RASPA_DIR must contain the RASPA forcefield and molecule data." >&2
    exit 2
fi
simulate=${RASPA_CMD:-$RASPA_DIR/bin/simulate}
if ! command -v "$simulate" >/dev/null 2>&1; then
    echo "ERROR: RASPA executable not found: $simulate" >&2
    exit 127
fi

export OMP_NUM_THREADS=1
if [[ "$input" == simulation.input ]]; then
    exec "$simulate"
fi
exec "$simulate" -i "$input"
