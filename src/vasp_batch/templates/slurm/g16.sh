#!/bin/bash
#SBATCH --job-name=test
#SBATCH --nodes=1
#SBATCH --ntasks=28
#SBATCH --ntasks-per-node=28
#SBATCH --cpus-per-task=1
#SBATCH --partition=normal,normal1,normal2,normal3,normal4
#SBATCH --output=%j.out
#SBATCH --error=%j.err

cd -- "${SLURM_SUBMIT_DIR:-$PWD}" || exit 2
input=${1:-${GAUSS_INPUT:-}}
if [[ -z "$input" || ! -f "$input" ]]; then
    echo "ERROR: supply an existing Gaussian input file (sbatch g16.sh input.gjf)." >&2
    exit 2
fi

choose_gaussian() {
    local candidate
    for candidate in g16 g09; do
        if [[ -n ${GAUSS_ROOT:-} && -x "$GAUSS_ROOT/$candidate/$candidate" ]] ||
            command -v "$candidate" >/dev/null 2>&1; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    return 1
}

if [[ -z ${GAUSS_BIN:-} ]]; then
    GAUSS_BIN=$(choose_gaussian) || {
        echo "ERROR: g16/g09 unavailable. Set GAUSS_BIN or GAUSS_ROOT." >&2
        exit 127
    }
fi
if [[ -n ${GAUSS_ROOT:-} ]]; then
    case "${GAUSS_BIN##*/}" in
        g16)
            export g16root="$GAUSS_ROOT"
            profile="$g16root/g16/bsd/g16.profile"
            ;;
        g09)
            export g09root="$GAUSS_ROOT"
            profile="$g09root/g09/bsd/g09.profile"
            ;;
        *) profile= ;;
    esac
    if [[ -n "$profile" ]]; then
        if [[ -r "$profile" ]]; then
            source "$profile" || exit 2
        fi
        export PATH="$GAUSS_ROOT/${GAUSS_BIN##*/}:$PATH"
    fi
fi
if ! command -v "$GAUSS_BIN" >/dev/null 2>&1; then
    echo "ERROR: Gaussian executable not found: $GAUSS_BIN" >&2
    exit 127
fi

scratch=$(mktemp -d -- "${TMPDIR:-/tmp}/gaussian.XXXXXXXXXX") || exit 2
readonly scratch
trap 'rm -rf -- "$scratch"' EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
export GAUSS_SCRDIR="$scratch"

name=${input%.gjf}
name=${name%.com}
printf 'Gaussian started at %s\n' "$(date)"
"$GAUSS_BIN" < "$input" > "$name.log"
status=$?
printf 'Gaussian ended at %s (exit=%s)\n' "$(date)" "$status"
exit "$status"
