#!/bin/bash
#SBATCH --job-name=vasp_batch
#SBATCH --nodes=1
#SBATCH --ntasks=28
#SBATCH --ntasks-per-node=28
#SBATCH --cpus-per-task=1
#SBATCH --partition=normal,normal1,normal2,normal3,normal4
#SBATCH --output=%j.out
#SBATCH --error=%j.err

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd) || exit 2
cd -- "${SLURM_SUBMIT_DIR:-$PWD}" || exit 2
# The CLI validates restart geometries and convergence for every calculation.
if [[ -n ${VASP_BATCH_CLI:-} ]]; then
    exec "$VASP_BATCH_CLI" run "$@"
fi
if command -v vasp-batch >/dev/null 2>&1; then
    exec vasp-batch run "$@"
fi
if [[ -n ${VASP_BATCH_SOURCE:-} ]]; then
    source_root=$VASP_BATCH_SOURCE
elif [[ -d "$PWD/src/vasp_batch" ]]; then
    source_root=$PWD/src
else
    source_root=$script_dir/../src
fi
if [[ -d "$source_root/vasp_batch" ]] && command -v python3 >/dev/null 2>&1; then
    export PYTHONPATH="$source_root${PYTHONPATH:+:$PYTHONPATH}"
    exec python3 -m vasp_batch run "$@"
fi
echo "ERROR: install vasp-batch or set VASP_BATCH_SOURCE to the repository src directory." >&2
exit 2
