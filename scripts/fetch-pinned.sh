#!/bin/bash
# Fetches one commit of a Git repository into a directory and checks it
# out: `make singlestep-data` and `make musashi`, into the ignored
# external/.  Does nothing if the directory already holds that commit.
#
# usage: fetch-pinned.sh URL COMMIT DIRECTORY
set -euo pipefail

readonly URL="$1"
readonly COMMIT="$2"
readonly DIRECTORY="$3"

if [[ -e "${DIRECTORY}" ]]; then
  if [[ "$(git -C "${DIRECTORY}" rev-parse HEAD 2>/dev/null)" \
    == "${COMMIT}" ]]; then
    exit 0
  fi
  echo "${DIRECTORY} exists, but not at ${COMMIT};" \
    "remove it to fetch again" >&2
  exit 1
fi

mkdir -p "${DIRECTORY}"
git -C "${DIRECTORY}" init -q
git -C "${DIRECTORY}" fetch -q --depth 1 "${URL}" "${COMMIT}"
git -C "${DIRECTORY}" checkout -q FETCH_HEAD
[[ "$(git -C "${DIRECTORY}" rev-parse HEAD)" == "${COMMIT}" ]]
