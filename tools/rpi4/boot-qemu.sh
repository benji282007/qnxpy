#!/bin/bash
# Boot the image in QEMU's Raspberry Pi 4 machine. The console is the Pi's mini UART (2nd serial).
#   tools/rpi4/boot-qemu.sh <dir from make-image.sh>
# QEMU passes rpi4-qemu.dtb in x0; it cannot go at 0x100 as on a real Pi, because QNX's
# startup uses 0x100 as its mailbox buffer. Quit with Ctrl-A X.
D=${1:?usage: boot-qemu.sh <image dir>}
[ -f "$D/rpi4-qemu.dtb" ] || dtc -q -I dts -O dtb -o "$D/rpi4-qemu.dtb" "$(dirname "$0")/rpi4-qemu.dts"
exec qemu-system-aarch64 -M raspi4b -kernel "$D/ifs-qnxpy-rpi4.bin" -dtb "$D/rpi4-qemu.dtb" \
    -display none -serial null -serial mon:stdio
