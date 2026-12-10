#!/bin/bash
#SBATCH --job-name=lobster_batch
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=28
#SBATCH --time=24:00:00

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd) || exit 2
cd -- "${SLURM_SUBMIT_DIR:-$PWD}" || exit 2

if [[ -n ${LOBSTER_CONFIG:-} ]]; then
    config=$LOBSTER_CONFIG
else
    config=
    for candidate in "$PWD/vasp_config/config.sh" "$PWD/script/vasp_config/config.sh" "$script_dir/vasp_config/config.sh"; do
        if [[ -f "$candidate" ]]; then
            config=$candidate
            break
        fi
    done
fi
if [[ -n "$config" && -f "$config" ]]; then
    # Legacy configs may assign shell variables without exporting them.
    set -a
    source "$config" || exit 2
    set +a
fi

# Use vasp-batch lobster init to create inputs and lobster summary for ICOHP.
if [[ -n ${VASP_BATCH_CLI:-} ]]; then
    exec "$VASP_BATCH_CLI" lobster run "$@"
fi
if command -v vasp-batch >/dev/null 2>&1; then
    exec vasp-batch lobster run "$@"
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
    exec python3 -m vasp_batch lobster run "$@"
fi
echo "ERROR: install vasp-batch or set VASP_BATCH_SOURCE to the repository src directory." >&2
exit 2
