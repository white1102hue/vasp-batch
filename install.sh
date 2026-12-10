#!/usr/bin/env bash
set -euo pipefail

usage() {
    printf '%s\n' 'Usage: ./install.sh [--prefix DIR] [--pip] [--force-config] [--help]' \
        'Default prefix: $HOME/.local. Default installation needs only Python 3.8+.'
}

prefix=$HOME/.local
use_pip=0
force_config=0
while (( $# )); do
    case "$1" in
        --prefix)
            [[ $# -ge 2 && -n "$2" ]] || { echo 'ERROR: --prefix needs a directory.' >&2; exit 2; }
            prefix=$2
            shift 2
            ;;
        --pip) use_pip=1; shift ;;
        --force-config) force_config=1; shift ;;
        --help|-h) usage; exit 0 ;;
        *) echo "ERROR: unknown option $1" >&2; usage >&2; exit 2 ;;
    esac
done

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' || {
    echo 'ERROR: Python 3.8 or newer is required.' >&2
    exit 2
}

mkdir -p -- "$prefix/bin" "$prefix/lib"
prefix=$(cd -- "$prefix" && pwd -P)
destination=$prefix/lib/vasp-batch
if [[ -e "$destination" || -L "$destination" ]]; then
    if [[ -L "$destination" || ! -f "$destination/.vasp-batch-install" ]]; then
        echo "ERROR: refusing to replace unrecognized installation $destination" >&2
        exit 2
    fi
fi
for command in vasp-batch vbatch; do
    wrapper=$prefix/bin/$command
    if [[ -e "$wrapper" || -L "$wrapper" ]]; then
        if [[ -L "$wrapper" || ! -f "$wrapper" ]] ||
            ! grep -Fxq '# Installed by vasp-batch install.sh' "$wrapper"; then
            echo "ERROR: refusing to replace unrecognized executable $wrapper" >&2
            exit 2
        fi
    fi
done

stage=$(mktemp -d -- "$prefix/lib/.vasp-batch-install.XXXXXXXXXX")
cleanup() {
    if [[ -d "$stage/previous" && ! -e "$destination" ]]; then
        mv -- "$stage/previous" "$destination" || return
    fi
    rm -rf -- "$stage"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
mkdir -- "$stage/package"
if (( use_pip )); then
    (
        cd -- "$repo"
        python3 -m pip install --no-build-isolation --no-deps --no-index --no-cache-dir \
            --ignore-installed --target "$stage/package" .
    )
else
    cp -R -- "$repo/src/vasp_batch" "$stage/package/vasp_batch"
fi
printf '%s\n' 'vasp-batch 1.0.0' > "$stage/package/.vasp-batch-install"

for command in vasp-batch vbatch; do
    {
        printf '%s\n' '#!/usr/bin/env bash' '# Installed by vasp-batch install.sh'
        printf 'library=%q\n' "$destination"
        printf '%s\n' 'export PYTHONPATH="$library${PYTHONPATH:+:$PYTHONPATH}"' \
            'exec python3 -m vasp_batch "$@"'
    } > "$stage/$command"
    chmod 755 -- "$stage/$command"
done

config_args=(--config "${VASP_BATCH_CONFIG:-$HOME/.config/vasp-batch/config.ini}")
if (( force_config )); then
    config_args+=(--force)
fi
PYTHONPATH="$stage/package" python3 -m vasp_batch config init "${config_args[@]}"
if [[ -d "$destination" ]]; then
    mv -- "$destination" "$stage/previous"
fi
mv -- "$stage/package" "$destination"
for command in vasp-batch vbatch; do
    mv -f -- "$stage/$command" "$prefix/bin/$command"
done
printf 'Installed vasp-batch and vbatch in %s/bin\n' "$prefix"
