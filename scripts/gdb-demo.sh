#!/bin/bash
# A source-level gdb session against the runner on the demo board
# (docs/gdb-firmware.md): `make gdb`.  gdb loads demo.elf, breaks in an
# ISR, unwinds through its exception frame into the interrupted code,
# watches `ticks`, steps C, catches the `f` command's address error at
# fault_entry and unwinds into `fault`, then detaches and the run
# finishes; its output and the console's are checked.  Needs gdb with
# the m68k target: gdb-multiarch, or set GDB.
#
# usage: gdb-demo.sh
set -euo pipefail

readonly GDB="${GDB:-gdb-multiarch}"
readonly LIMIT="${GDB_TIMEOUT:-60}"

# The scratch directory and the runner's pid, for cleanup.
work=""
runner=""

cleanup() {
  if [[ -n "${runner}" ]]; then
    kill "${runner}" 2>/dev/null || true
  fi
  rm -rf "${work}"
}

main() {
  if ! command -v "${GDB}" >/dev/null 2>&1; then
    echo "${GDB} not found: install gdb-multiarch," \
      "or set GDB to an m68k gdb" >&2
    exit 2
  fi

  work="$(mktemp -d)"
  trap cleanup EXIT

  # The console reads a file, not the terminal gdb has.
  printf 'p\nf\nt\n' >"${work}/console.in"

  cargo build -q -p mc683xx-run
  timeout "${LIMIT}" target/debug/mc683xx-run examples/boards/demo.toml \
    --bind console=stdio --seconds 3 --input-after 0.01 --gdb 127.0.0.1:0 \
    <"${work}/console.in" >"${work}/console.out" 2>"${work}/runner.err" &
  runner=$!
  local tries=0
  until grep -q 'waiting for gdb on' "${work}/runner.err"; do
    (( tries += 1 ))
    if (( tries > 100 )); then
      cat "${work}/runner.err" >&2
      exit 1
    fi
    sleep 0.1
  done
  local address
  address="$(sed -n 's/^mc683xx-run: waiting for gdb on //p' \
    "${work}/runner.err")"

  # crt0.S's entry stubs describe the exception frame (CPU32RM 6.4), so
  # bt unwinds from an ISR into the code it interrupted.
  local status=0
  timeout "${LIMIT}" "${GDB}" -batch -nx examples/boards/demo.elf \
    -ex "target remote ${address}" \
    -ex 'break pit_isr' \
    -ex 'continue' \
    -ex 'bt' \
    -ex 'up 2' \
    -ex 'print ticks' \
    -ex 'info registers system' \
    -ex 'delete' \
    -ex 'watch ticks' \
    -ex 'continue' \
    -ex 'continue' \
    -ex 'delete' \
    -ex 'break primes' \
    -ex 'continue' \
    -ex 'bt' \
    -ex 'list' \
    -ex 'next' \
    -ex 'next' \
    -ex 'finish' \
    -ex 'delete' \
    -ex 'break fault_entry' \
    -ex 'continue' \
    -ex "info symbol \$pc" \
    -ex "x/6hx \$sp" \
    -ex 'bt' \
    -ex 'delete' \
    -ex 'detach' \
    >"${work}/gdb.out" 2>&1 || status=$?
  cat "${work}/gdb.out"
  if (( status != 0 )); then
    echo "gdb-demo: ${GDB} failed or timed out" >&2
    exit 1
  fi
  wait "${runner}" || status=$?
  runner=""
  cat "${work}/console.out"
  echo
  if (( status != 0 )); then
    cat "${work}/runner.err" >&2
    echo "gdb-demo: the runner failed or timed out" >&2
    exit 1
  fi

  # The address error's frame is format $C, vector offset $00C (CPU32RM
  # 6.4, Figure 6-6), its fault address $100001.
  local expected
  for expected in \
    'Breakpoint 1, pit_isr () at main.c' \
    '^#1  <signal handler called>$' \
    '^#2  0x[0-9a-f]* in [a-z_]* (.*) at main.c:[0-9]*$' \
    '[$]1 = 0' \
    'vbr  *0x0' \
    'Old value = 0' \
    'New value = 1' \
    'primes () at main.c' \
    '#1 .* in command_loop () at main.c' \
    'for (int n = 0; n < PRIME_LIMIT; n++)' \
    '^command_loop () at main.c' \
    '^fault_entry in section .text' \
    '0xc00c	0x0010	0x0001' \
    '^#1  fault () at main.c' \
    'detached'; do
    if ! grep -q "${expected}" "${work}/gdb.out"; then
      echo "gdb-demo: no '${expected}' in gdb's output" >&2
      exit 1
    fi
  done
  for expected in \
    '168 primes below 1000' \
    'exception: vector 3, format [$]c' \
    'uptime '; do
    if ! grep -q "${expected}" "${work}/console.out"; then
      echo "gdb-demo: no '${expected}' on the console" >&2
      exit 1
    fi
  done
  echo "gdb-demo: ok"
}

main "$@"
