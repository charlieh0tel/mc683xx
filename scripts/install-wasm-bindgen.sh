#!/bin/bash
# Installs the wasm-bindgen CLI `make wasm` and `make npm-package` bind
# with into a directory, from the release's prebuilt x86_64 Linux
# binary, checked against its SHA-256: for CI's `wasm` job and the
# release's `npm` job, which put the directory on PATH.  Its version is
# crates/wasm/Cargo.toml's exact wasm-bindgen; a change to one is a
# change to both, and to the checksum.
#
# CI runs it with `sh`, so it keeps to what dash runs too.
#
# usage: install-wasm-bindgen.sh DIRECTORY
set -eu

readonly VERSION=0.2.130
# The release's wasm-bindgen-0.2.130-x86_64-unknown-linux-musl.tar.gz.
readonly SHA256=9687f3bb551b9f66f37ed32a40d7913a00f7962db653054e56857bc306c3227f
readonly NAME="wasm-bindgen-${VERSION}-x86_64-unknown-linux-musl"
readonly RELEASES=https://github.com/wasm-bindgen/wasm-bindgen/releases/download
readonly DIRECTORY="$1"
readonly ARCHIVE="${DIRECTORY}/${NAME}.tar.gz"

if ! grep -q "^wasm-bindgen = \"=${VERSION}\"\$" crates/wasm/Cargo.toml; then
  echo "crates/wasm/Cargo.toml does not pin wasm-bindgen =${VERSION}" >&2
  exit 1
fi

mkdir -p "${DIRECTORY}"
curl -fsSL -o "${ARCHIVE}" "${RELEASES}/${VERSION}/${NAME}.tar.gz"
echo "${SHA256}  ${ARCHIVE}" | sha256sum -c -
tar -xzf "${ARCHIVE}" -C "${DIRECTORY}" --strip-components=1 \
  "${NAME}/wasm-bindgen"
rm "${ARCHIVE}"
"${DIRECTORY}/wasm-bindgen" --version
