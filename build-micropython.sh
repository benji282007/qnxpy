#!/bin/bash
# Build MicroPython for QNX SDP 8.0 (x86_64 + aarch64le) with the `qnx` module,
# using the qnx-ports recipe in ports/micropython.
#   ./build-micropython.sh [path/to/micropython-checkout]
# Without an argument, upstream is cloned at the pinned commit into third_party/.
set -euo pipefail
: "${QNX_TARGET:?source qnxsdp-env.sh first}"
HERE="$(cd "$(dirname "$0")" && pwd)"
MP="${1:-$HERE/third_party/micropython}"
REV="$(cat "$HERE/ports/micropython/UPSTREAM_COMMIT")"
if [ ! -d "$MP/.git" ]; then
  git init -q "$MP"
  git -C "$MP" remote add origin https://github.com/micropython/micropython
  git -C "$MP" fetch -q --depth 1 origin "$REV"
  git -C "$MP" checkout -q FETCH_HEAD
fi
git -C "$MP" submodule update --init --depth 1 lib/micropython-lib
make -C "$MP/mpy-cross" -j4
make -C "$HERE/ports/micropython" QNX_PROJECT_ROOT="$MP" MICROPY_USER_C_MODULES="$HERE/micropython"
for d in x86_64:nto-x86_64-o aarch64le:nto-aarch64-le; do
  mkdir -p "$HERE/build/${d%%:*}"
  cp "$HERE/ports/micropython/${d#*:}/build/micropython" "$HERE/build/${d%%:*}/micropython"
  echo "built build/${d%%:*}/micropython"
done
