#!/bin/bash
# Build MicroPython for QNX SDP 8.0 with the `qnx` module (x86_64 + aarch64le).
#   ./build-micropython.sh [path/to/micropython-checkout]
# The checkout is cloned and patched automatically if it does not exist.
set -euo pipefail
: "${QNX_TARGET:?source qnxsdp-env.sh first}"
HERE="$(cd "$(dirname "$0")" && pwd)"
MP="${1:-$HERE/../micropython}"
if [ ! -d "$MP" ]; then
  git clone https://github.com/micropython/micropython "$MP"
  git -C "$MP" checkout "$(cat "$HERE/micropython/UPSTREAM_COMMIT")"
  git -C "$MP" am "$HERE"/micropython/patches/*.patch
fi
git -C "$MP" submodule update --init --depth 1 lib/micropython-lib
make -C "$MP/mpy-cross" -j4
for arch in x86_64 aarch64le; do
  case $arch in x86_64) t=ntox86_64 ;; aarch64le) t=ntoaarch64 ;; esac
  make -C "$MP/ports/unix" -j4 VARIANT=qnx QNX_ARCH=$arch BUILD=build-qnx-$arch \
       USER_C_MODULES="$HERE/micropython" \
       CC=$t-gcc LD=$t-gcc STRIP=$t-strip SIZE=$t-size
  mkdir -p "$HERE/build/$arch"
  cp "$MP/ports/unix/build-qnx-$arch/micropython" "$HERE/build/$arch/micropython"
  echo "built build/$arch/micropython"
done
