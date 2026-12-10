#!/bin/bash -l
#SBATCH --job-name=cp2k
#SBATCH --nodes=1
#SBATCH --ntasks=28
#SBATCH --ntasks-per-node=28
#SBATCH --cpus-per-task=1
#SBATCH --partition=normal,normal1,normal2,normal3,normal4
#SBATCH --output=%j.out
#SBATCH --error=%j.err

cd -- "${SLURM_SUBMIT_DIR:-$PWD}" || exit 2
inputfile=${1:-${CP2K_INPUT:-}}
if [[ -z "$inputfile" || ! -f "$inputfile" ]]; then
    echo "ERROR: supply an existing CP2K input file (sbatch cp2k.sh input.inp)." >&2
    exit 2
fi

module_list="${CP2K_MODULES-gcc/10.2.0}"
if [[ -n "$module_list" ]]; then
    if ! type module >/dev/null 2>&1; then
        echo "ERROR: module command unavailable (requested: $module_list)." >&2
        exit 2
    fi
    read -r -a requested_modules <<< "$module_list"
    module purge && module load "${requested_modules[@]}" || exit 2
fi
gcc_lib_dir=${CP2K_GCC_LIB_DIR-/data/app/gcc10.2.0/lib64}
if [[ -n "$gcc_lib_dir" ]]; then
    export LD_LIBRARY_PATH="$gcc_lib_dir${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi
intel_setvars=${CP2K_INTEL_SETVARS-/data/soft/intel/oneapi2022/setvars.sh}
if [[ -n "$intel_setvars" ]]; then
    intel_log=$(mktemp 2>/dev/null) || intel_log=/dev/null
    if [[ ! -r "$intel_setvars" ]] || ! source "$intel_setvars" >"$intel_log" 2>&1; then
        if [[ "$intel_log" != /dev/null ]]; then
            cat -- "$intel_log" >&2
            rm -f -- "$intel_log"
        fi
        echo "ERROR: could not load oneAPI environment: $intel_setvars" >&2
        exit 2
    fi
    if [[ "$intel_log" != /dev/null ]]; then
        rm -f -- "$intel_log"
    fi
fi
cp2k_root=${CP2K_ROOT-/data/app/cp2k-oneapi/cp2k-2023.2}
if [[ -n "$cp2k_root" ]]; then
    export cp2k_path="$cp2k_root"
    export PATH="$cp2k_root/exe/local:$PATH"
    toolchain="$cp2k_root/tools/toolchain/install/setup"
    if [[ ! -r "$toolchain" ]] || ! source "$toolchain"; then
        echo "ERROR: could not load CP2K toolchain: $toolchain" >&2
        exit 2
    fi
fi

CP2K_CMD=${CP2K_CMD:-cp2k.psmp}
if ! command -v "$CP2K_CMD" >/dev/null 2>&1; then
    echo "ERROR: CP2K executable not found: $CP2K_CMD" >&2
    exit 127
fi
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
ulimit -s unlimited 2>/dev/null || echo "WARNING: could not raise stack limit." >&2

jobname=${inputfile##*/}
jobname=${jobname%.inp}
outfile="$jobname.out"
"$MPI_CMD" -np "$NPROCS" "$CP2K_CMD" -i "$inputfile" > "$outfile"
status=$?

awk '
    /Convergence in step size/ { step = $NF }
    /Convergence in RMS step/ { rms_step = $NF }
    /Conv[.] in gradients/ { gradient = $NF }
    /Conv[.] in RMS gradients/ { rms_gradient = $NF }
    END {
        printf "Step_size    : %s\n", step
        printf "RMS_step     : %s\n", rms_step
        printf "Gradient     : %s\n", gradient
        printf "RMS_gradient : %s\n", rms_gradient
    }
' < "$outfile" > "result_${jobname}.txt"
summary_status=$?
if (( status != 0 )); then
    echo "ERROR: CP2K exited with status $status." >&2
    exit "$status"
fi
exit "$summary_status"
