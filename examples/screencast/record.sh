#!/bin/bash
# Records the README's screencast: the demo board under mc683xx-run on
# the left, gdb-multiarch attached on the right, in a tmux session this
# script types into, recorded by asciinema and rendered by agg.
#
#   examples/screencast/record.sh [AGG]
#
# From the repository's top, with asciinema, tmux and gdb-multiarch on
# PATH and agg at AGG (agg on PATH by default).  It writes
# examples/screencast/demo.cast and docs/demo.gif.
set -euo pipefail

readonly HERE=examples/screencast
readonly CAST="${HERE}/demo.cast"
readonly GIF=docs/demo.gif
readonly SOCKET=mc683xx-cast
readonly SESSION=cast
readonly PORT=1234
readonly CAST_COLUMNS=158
readonly CAST_ROWS=36
readonly CONSOLE="${SESSION}:0.0"
readonly GDB_PANE="${SESSION}:0.1"
# The demo's files, at a path that names no one's home (gdb shows a
# link's target).
readonly TOP=/tmp/mc683xx

tmux() { command tmux -L "${SOCKET}" "$@"; }

# Waits until `pane` shows `text`, for at most 30 seconds.
wait_for() {
  local pane="$1" text="$2" i
  for (( i = 0; i < 300; i++ )); do
    if tmux capture-pane -p -t "${pane}" | grep -qF -- "${text}"; then
      return
    fi
    sleep 0.1
  done
  echo "record.sh: never saw '${text}' in pane ${pane}" >&2
  tmux capture-pane -p -t "${pane}" >&2
  exit 1
}

# Waits until the demo's prompt, `>`, is the console's last line (a
# pane's capture drops trailing blanks).
wait_prompt() {
  local i
  for (( i = 0; i < 300; i++ )); do
    if tmux capture-pane -p -t "${CONSOLE}" \
      | grep -v '^[[:space:]]*$' \
      | tail -1 \
      | grep -qx '>'; then
      return
    fi
    sleep 0.1
  done
  echo "record.sh: never saw the demo's prompt" >&2
  exit 1
}

# Types `text` into `pane` a key at a time, then Enter unless told not to.
type_in() {
  local pane="$1" text="$2" enter="${3:-yes}" i
  for (( i = 0; i < ${#text}; i++ )); do
    tmux send-keys -t "${pane}" -l -- "${text:i:1}"
    sleep 0.06
  done
  if [[ "${enter}" == yes ]]; then
    tmux send-keys -t "${pane}" Enter
  fi
}

# A gdb command, typed, then its prompt waited for.
gdb_do() {
  type_in "${GDB_PANE}" "$1"
  sleep "${2:-1.2}"
}

main() {
  local agg="${1:-agg}"

  cargo build --release -q -p mc683xx-run

  # Each pane a plain shell in a copy of the demo's files, the
  # firmware's sources linked in, the runner just built on its PATH;
  # tmux's server goes with the script, however it ends, and the
  # recording with it.
  rm -rf "${TOP}"
  mkdir -p "${TOP}/examples/boards" "${TOP}/examples/firmware"
  cp examples/boards/demo.toml examples/boards/demo.bin \
    examples/boards/demo.elf "${TOP}/examples/boards/"
  ln -s "${PWD}/examples/firmware/demo" "${TOP}/examples/firmware/demo"
  local shell="cd ${TOP} && env PATH=${PWD}/target/release:${PATH}"
  shell+=" PS1='\$ ' bash --norc --noprofile"
  tmux kill-server 2>/dev/null || true
  trap 'tmux kill-server 2>/dev/null || true; rm -rf "${TOP}"' EXIT
  tmux -f /dev/null new-session -d -s "${SESSION}" -x "${CAST_COLUMNS}" \
    -y "${CAST_ROWS}" -n demo "${shell}"
  tmux set -g status off
  tmux set -g pane-border-style fg=colour240
  tmux set -g pane-active-border-style fg=colour240
  tmux split-window -h -t "${SESSION}" -l 76 "${shell}"

  asciinema rec --overwrite --quiet \
    --cols "${CAST_COLUMNS}" --rows "${CAST_ROWS}" --idle-time-limit 2 \
    --title "mc683xx: the demo board under gdb" \
    -c "tmux -L ${SOCKET} attach -t ${SESSION}" "${CAST}" &
  local recorder=$!
  sleep 1.5

  # The board: power-on reset, then it waits for gdb.
  local run="mc683xx-run examples/boards/demo.toml"
  type_in "${CONSOLE}" "${run} --gdb 127.0.0.1:${PORT} --bind console=tty"
  sleep 1.5
  # gdb: attach, and run the firmware.
  type_in "${GDB_PANE}" "gdb-multiarch -q -nx examples/boards/demo.elf"
  wait_for "${GDB_PANE}" "(gdb)"
  local setting
  for setting in "set pagination off" "set confirm off"; do
    tmux send-keys -t "${GDB_PANE}" -l "${setting}" \
      && tmux send-keys -t "${GDB_PANE}" Enter
  done
  sleep 0.5
  tmux send-keys -t "${GDB_PANE}" C-l
  gdb_do "target remote :${PORT}" 1.5
  gdb_do "continue" 1
  wait_prompt

  # A Mandelbrot set, from the firmware's fixed-point C.
  type_in "${CONSOLE}" "m"
  sleep 1.5
  wait_prompt
  sleep 1.5

  # A breakpoint: stop, set it, and run into it from the console.
  tmux send-keys -t "${GDB_PANE}" C-c
  sleep 1
  gdb_do "break primes"
  gdb_do "continue" 0.8
  type_in "${CONSOLE}" "p"
  wait_for "${GDB_PANE}" "primes ()"
  sleep 1
  gdb_do "bt" 1.5
  gdb_do "next" 1.2
  gdb_do "continue" 1.5

  # Stop on fault: the board stops at the bus or address error itself,
  # before the firmware takes it.
  tmux send-keys -t "${GDB_PANE}" C-c
  sleep 1
  gdb_do "delete" 0.6
  gdb_do "monitor faults stop" 1
  gdb_do "continue" 0.8
  type_in "${CONSOLE}" "f"
  wait_for "${GDB_PANE}" "SIGBUS"
  sleep 1.5
  gdb_do "monitor faults" 2
  gdb_do "monitor faults take" 1
  gdb_do "continue" 2.5

  # Let go: the board runs on, then Ctrl-] ends it.
  tmux send-keys -t "${GDB_PANE}" C-c
  sleep 1
  gdb_do "detach" 2
  tmux send-keys -t "${CONSOLE}" C-]
  sleep 1.5

  tmux kill-server
  rm -rf "${TOP}"
  trap - EXIT
  wait "${recorder}" || true
  # The recording ends on the session's last screen, not tmux leaving it.
  python3 - "${CAST}" <<'TRIM'
import json, sys
path = sys.argv[1]
lines = open(path).read().splitlines()
events = [json.loads(line) for line in lines[1:]]
end = next(
    (index for index, (_, _, data) in enumerate(events)
     if "\x1b[?1049l" in data or "[server exited]" in data or "[exited]" in data),
    len(events),
)
with open(path, "w") as cast:
    print(lines[0], file=cast)
    for event in events[:end]:
        print(json.dumps(event), file=cast)
TRIM
  "${agg}" --font-size 14 --theme monokai --idle-time-limit 2 \
    --last-frame-duration 3 "${CAST}" "${GIF}"
  ls -l "${CAST}" "${GIF}"
}

main "$@"
