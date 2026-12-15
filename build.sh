#!/bin/bash
# Cross-compile qnxpy for QNX SDP 8.0 (run with the SDP environment sourced).
#   ./build.sh            -> build/x86_64 and build/aarch64le
set -euo pipefail
: "${QNX_TARGET:?source qnxsdp-env.sh first}"
cd "$(dirname "$0")"
PYINC="$QNX_TARGET/usr/include/python3.13"
CFLAGS="-O2 -Wall -Wextra -Wno-unused-parameter -Wno-missing-field-initializers -fPIC"
for arch in x86_64 aarch64le; do
  out=build/$arch; mkdir -p "$out"
  cc="qcc -Vgcc_nto$arch"
  $cc $CFLAGS -shared -I"$PYINC" -Isrc src/qnxpy_core.c src/qnxpy_cpython.c -o "$out/qnxpy.so"
  for e in qnxmsg sensor_c thermostat speedmon; do $cc -O2 -Wall "examples/$e.c" -o "$out/$e" -lm; done
  $cc -O2 -Wall -DTHERMOSTAT_V1 examples/thermostat.c -o "$out/thermostat_v1" -lm
  for t in tools/*.c; do [ -e "$t" ] && $cc -O2 -Wall "$t" -o "$out/$(basename "${t%.c}")"; done
  echo "built $out: $(ls "$out" | tr '\n' ' ')"
done
