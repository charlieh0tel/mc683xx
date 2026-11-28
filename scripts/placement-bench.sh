#!/bin/bash
# Compares two commits' speed across code placements (docs/performance.md,
# Comparing placements): N builds of each, each relinked with its
# functions in another order (rust-lld's --shuffle-sections, the build's
# own flags kept), each run at every place the kernel can map the Python
# module at (ASLR off, the module moved 2 MB at a time through its eight
# places modulo 16 MB), the runs rotated, then an exact permutation test
# on the builds' means.  Opt-in, gates nothing; x86_64 Linux.
#
#   scripts/placement-bench.sh [options] BASE CANDIDATE
#
#   -n BUILDS  builds a side (default 8)
#   -r REPS    runs of each build at each place (default 1)
#   -c CPU     the CPU to pin to, best a performance core whose sibling
#              is idle (default 2)
#   -k CASE    write_register (default), write, code, none: a bare
#              Machine's move.l/addq/bra loop with that hook (none: no
#              hook); or "kernel ARGS...", benches/examples/iterations.rs
#              with ARGS (e.g. "kernel demo mandelbrot 30"), one place
#
# BASE and CANDIDATE are git revisions.  The Python cases need `make
# python`'s .venv (its interpreter and maturin).  Work goes under
# target/placement-bench/.
set -eu

builds=8 reps=1 cpu=2 case=write_register
while getopts n:r:c:k: option; do
    case $option in
    n) builds=$OPTARG ;;
    r) reps=$OPTARG ;;
    c) cpu=$OPTARG ;;
    k) case=$OPTARG ;;
    *) sed -n '2,25p' "$0" >&2; exit 2 ;;
    esac
done
shift $((OPTIND - 1))
[ $# -eq 2 ] || { sed -n '2,25p' "$0" >&2; exit 2; }

root=$(cd "$(dirname "$0")/.." && pwd)
work=$root/target/placement-bench
venv=$root/.venv
mkdir -p "$work"
kernel=no
case $case in kernel*) kernel=yes ;; esac
if [ $kernel = no ] && [ ! -x "$venv/bin/maturin" ]; then
    echo "placement-bench: run \`make python\` first, for $venv" >&2
    exit 1
fi

# build SIDE REVISION: the side's builds, each linked in its own order.
build() {
    side=$1 tree=$work/$1/tree
    rm -rf "$tree"
    mkdir -p "$tree"
    # -m: files dated now, so cargo rebuilds what changed since the last run
    git -C "$root" archive "$2" | tar -x -m -C "$tree"
    for n in $(seq 1 "$builds"); do
        link=(-C "link-arg=-Wl,--shuffle-sections=*=$n")
        out=$work/$side/build-$n
        rm -rf "$out"
        mkdir -p "$out"
        if [ $kernel = yes ]; then
            (cd "$tree" && CARGO_TARGET_DIR=$work/$side/target cargo rustc --quiet \
                --release -p mc683xx-bench --example iterations -- "${link[@]}")
            # the newest build of it, under its hashed name
            newest=
            for file in "$work/$side/target/release/examples"/iterations-*; do
                case $file in *.d) continue ;; esac
                if [ -z "$newest" ] || [ "$file" -nt "$newest" ]; then newest=$file; fi
            done
            cp "$newest" "$out/iterations"
        else
            (cd "$tree" && CARGO_TARGET_DIR=$work/$side/target "$venv/bin/maturin" build \
                --release --quiet -m crates/python/Cargo.toml -o "$out/wheel" -- "${link[@]}") \
                >"$out/build.log" 2>&1 || { cat "$out/build.log" >&2; exit 1; }
            "$venv/bin/python" -m zipfile -e "$out"/wheel/*.whl "$out/site"
        fi
        echo "built $side $n" >&2
    done
}

build base "$1"
build candidate "$2"

exec "${PYTHON:-python3}" "$root/scripts/placement_bench.py" "$work" "$builds" "$reps" "$cpu" "$kernel" "$venv/bin/python" "$case"
