#!/bin/bash
#
# Prints the publishable workspace crates whose version crates.io
# already has, from its sparse index, one per line.  Fails on any
# answer but 200 or 404.  As mc683xx-bdm's scripts/published-crates.sh.
#
# usage: published-crates.sh

set -euo pipefail

readonly INDEX=https://index.crates.io

# Prints a crate's path in the sparse index (the Cargo Book, Registry
# Index, Index files).
# Arguments:
#   The crate's name.
index_path() {
  local name=$1
  case ${#name} in
    1) echo "1/${name}" ;;
    2) echo "2/${name}" ;;
    3) echo "3/${name:0:1}/${name}" ;;
    *) echo "${name:0:2}/${name:2:2}/${name}" ;;
  esac
}

main() {
  # Global, so the EXIT trap still sees it after main returns.
  file=$(mktemp)
  trap 'rm -f "${file}"' EXIT

  local name version path status
  cargo metadata --no-deps --format-version 1 --locked \
    | jq -r '.packages[] | select(.publish != []) | "\(.name) \(.version)"' \
    | while read -r name version; do
      path=$(index_path "${name}")
      status=$(curl -sS -o "${file}" -w '%{http_code}' "${INDEX}/${path}")
      case ${status} in
        200)
          if jq -s -e --arg version "${version}" \
            'any(.[]; .vers == $version)' "${file}" >/dev/null; then
            echo "${name}"
          fi
          ;;
        404) ;;
        *)
          echo "${INDEX}/${path}: HTTP ${status}" >&2
          exit 1
          ;;
      esac
    done
}

main "$@"
