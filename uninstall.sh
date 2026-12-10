#!/usr/bin/env bash
set -euo pipefail

usage() {
    printf '%s\n' 'Usage: ./uninstall.sh [--prefix DIR] [--purge-config] [--help]' \
        'Default prefix: $HOME/.local. Use --purge-config to remove config.ini.'
}

prefix=$HOME/.local
purge=0
while (( $# )); do
    case "$1" in
        --prefix)
            [[ $# -ge 2 && -n "$2" ]] || { echo 'ERROR: --prefix needs a directory.' >&2; exit 2; }
            prefix=$2
            shift 2
            ;;
        --purge-config) purge=1; shift ;;
        --help|-h) usage; exit 0 ;;
        *) echo "ERROR: unknown option $1" >&2; usage >&2; exit 2 ;;
    esac
done

status=0
if [[ -d "$prefix" ]]; then
    prefix=$(cd -- "$prefix" && pwd -P)
    for command in vasp-batch vbatch; do
        wrapper=$prefix/bin/$command
        if [[ -e "$wrapper" || -L "$wrapper" ]]; then
            if [[ ! -L "$wrapper" && -f "$wrapper" ]] &&
                grep -Fxq '# Installed by vasp-batch install.sh' "$wrapper"; then
                rm -- "$wrapper"
            else
                echo "ERROR: unrecognized executable $wrapper" >&2
                status=1
            fi
        fi
    done
    destination=$prefix/lib/vasp-batch
    if [[ -e "$destination" || -L "$destination" ]]; then
        if [[ ! -L "$destination" && -f "$destination/.vasp-batch-install" ]]; then
            rm -rf -- "$destination"
        else
            echo "ERROR: unrecognized installation $destination" >&2
            status=1
        fi
    fi
fi
if (( purge )); then
    config=${VASP_BATCH_CONFIG:-$HOME/.config/vasp-batch/config.ini}
    if [[ "$config" == "~/"* ]]; then
        config=$HOME/${config:2}
    fi
    rm -f -- "$config"
fi
if (( status == 0 )); then
    echo 'vasp-batch uninstalled.'
fi
exit "$status"
