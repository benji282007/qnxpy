#!/bin/bash
# Build a QNX 8.0 Raspberry Pi 4 boot image that runs the qnxpy aarch64 smoke test at boot.
# Needs: the SDP environment sourced, ./build.sh and ./build-micropython.sh already run, and
# QNX's Raspberry Pi 4 BSP (Software Center: com.qnx.qnx800.bsp.hw.raspberrypi_bcm2711_rpi4).
#   tools/rpi4/make-image.sh <BSP zip or unpacked BSP dir> <new output dir>
# The image is QNX's rpi4.build with its startup script replaced by a minimal one: no watchdog
# (QEMU's would reset the board), no SD/USB/network/I2C/GPIO drivers, then smoke.sh.
set -euo pipefail
BSP=$1; OUT=$2
HERE=$(cd "$(dirname "$0")" && pwd); REPO=$(cd "$HERE/../.." && pwd)
[ -e "$OUT" ] && { echo "$OUT already exists; give a new directory"; exit 1; }
mkdir -p "$OUT"; OUT=$(cd "$OUT" && pwd)
if [ -f "$BSP" ]; then
    python3 -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])' "$BSP" "$OUT/bsp"
    BSP=$OUT/bsp
fi
BSP=$(cd "$BSP" && pwd)
python3 - "$BSP/images/rpi4.build" "$OUT/qnxpy-rpi4.build" "$REPO" "$HERE" <<'PY'
import sys
src, dst, repo, here = sys.argv[1:]
s = open(src).read()
old = "startup-bcm2711-rpi4 -v -D miniuart -W 2500 -u reg"
assert old in s, "unexpected rpi4.build: startup line changed"
s = s.replace(old, "startup-bcm2711-rpi4 -vv -D miniuart -u reg", 1)
a = s.index("[+script] startup-script = {"); b = s.index("\n}\n", a) + 3
script = """[+script] startup-script = {
    SYSNAME=nto
    TERM=qansi
    ENV=/etc/profile
    procmgr_symlink ../../proc/boot/ldqnx-64.so.2 /usr/lib/ldqnx-64.so.2
    pipe
    ksh -c "echo Welcome to QNX $(uname -r) on $(uname -m)"
    ksh /proc/boot/smoke.sh
    [+session] ksh &
}
"""
extra = ["", "# ---- qnxpy aarch64 smoke test ----"]
for b_ in ["micropython", "qnxmsg", "thermostat", "thermostat_v1"]:
    extra.append("[perms=0755] /proc/boot/%s=%s/build/aarch64le/%s" % (b_, repo, b_))
for f in ["sensor.py", "echo_server.py"]:
    extra.append("[perms=0644] /proc/boot/%s=%s/examples/%s" % (f, repo, f))
for f in ["smoke.sh", "mock_sensor.py", "mock_heater.py", "mp_reverse.py", "mp_client.py",
          "mp_drop.py", "mp_eio.py", "mp_gc.py"]:
    extra.append("[perms=0644] /proc/boot/%s=%s/%s" % (f, here, f))
for l in ["libc.so.6", "libm.so.3", "libgcc_s.so.1", "libsocket.so.4"]:
    extra.append("[-followlink] /lib/%s=${QNX_TARGET}/aarch64le/lib/%s" % (l, l))
open(dst, "w").write(s[:a] + script + s[b:] + "\n".join(extra) + "\n")
PY
dtc -q -I dts -O dtb -o "$OUT/rpi4-qemu.dtb" "$HERE/rpi4-qemu.dts" 2>/dev/null || echo "(dtc not found: compile rpi4-qemu.dts on the host)"
cd "$OUT" && mkifs -r "$BSP/prebuilt" -r "$BSP/install" qnxpy-rpi4.build ifs-qnxpy-rpi4.bin
echo "built $OUT/ifs-qnxpy-rpi4.bin"
