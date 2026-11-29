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

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
readonly ROOT
readonly WORK="${ROOT}/target/placement-bench"
readonly VENV="${ROOT}/.venv"

# Prints the header above, its usage, and fails.
usage() {
  sed -n '2,/^$/p' "$0" >&2
  exit 2
}

# build SIDE REVISION BUILDS KERNEL: the side's builds, each linked in
# its own order.
build() {
  local side="$1" revision="$2" builds="$3" kernel="$4"
  local tree="${WORK}/${side}/tree"
  rm -rf "${tree}"
  mkdir -p "${tree}"
  # -m: files dated now, so cargo rebuilds what changed since the last run
  git -C "${ROOT}" archive "${revision}" | tar -x -m -C "${tree}"
  local n out newest file
  local -a link
  for (( n = 1; n <= builds; n++ )); do
    link=(-C "link-arg=-Wl,--shuffle-sections=*=${n}")
    out="${WORK}/${side}/build-${n}"
    rm -rf "${out}"
    mkdir -p "${out}"
    if [[ "${kernel}" == yes ]]; then
      (cd "${tree}" \
        && CARGO_TARGET_DIR="${WORK}/${side}/target" cargo rustc --quiet \
          --release -p mc683xx-bench --example iterations -- "${link[@]}")
      # the newest build of it, under its hashed name
      newest=""
      for file in "${WORK}/${side}/target/release/examples"/iterations-*; do
        if [[ "${file}" == *.d ]]; then
          continue
        fi
        if [[ -z "${newest}" || "${file}" -nt "${newest}" ]]; then
          newest="${file}"
        fi
      done
      cp "${newest}" "${out}/iterations"
    else
      (cd "${tree}" \
        && CARGO_TARGET_DIR="${WORK}/${side}/target" "${VENV}/bin/maturin" \
          build --release --quiet -m crates/python/Cargo.toml \
          -o "${out}/wheel" -- "${link[@]}") \
        >"${out}/build.log" 2>&1 || { cat "${out}/build.log" >&2; exit 1; }
      "${VENV}/bin/python" -m zipfile -e "${out}"/wheel/*.whl "${out}/site"
    fi
    echo "built ${side} ${n}" >&2
  done
}

main() {
  local builds=8 reps=1 cpu=2 bench_case=write_register option
  while getopts n:r:c:k: option; do
    case "${option}" in
      n) builds="${OPTARG}" ;;
      r) reps="${OPTARG}" ;;
      c) cpu="${OPTARG}" ;;
      k) bench_case="${OPTARG}" ;;
      *) usage ;;
    esac
  done
  shift $(( OPTIND - 1 ))
  if (( $# != 2 )); then
    usage
  fi

  mkdir -p "${WORK}"
  local kernel=no
  if [[ "${bench_case}" == kernel* ]]; then
    kernel=yes
  fi
  if [[ "${kernel}" == no && ! -x "${VENV}/bin/maturin" ]]; then
    echo "placement-bench: run \`make python\` first, for ${VENV}" >&2
    exit 1
  fi

  build base "$1" "${builds}" "${kernel}"
  build candidate "$2" "${builds}" "${kernel}"

  exec "${PYTHON:-python3}" "${ROOT}/scripts/placement_bench.py" "${WORK}" \
    "${builds}" "${reps}" "${cpu}" "${kernel}" "${VENV}/bin/python" \
    "${bench_case}"
}

main "$@"
