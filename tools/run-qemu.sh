#!/bin/bash
# Boot a mkqnximage x86_64 QEMU image: KVM on Linux x86_64 hosts, TCG elsewhere (e.g. Apple Silicon).
#   QNX_IMG=path/to/output tools/run-qemu.sh          ssh -p 2222 root@localhost
# -snapshot: disk writes are discarded when QEMU exits.
O=${QNX_IMG:-./output}
# KVM when available (Linux x86_64 host), otherwise software emulation.
if [ -w /dev/kvm ]; then ACCEL="-accel kvm -cpu host"; else ACCEL="-accel tcg,thread=multi -cpu max"; fi
exec qemu-system-x86_64 -snapshot $ACCEL -smp 4 -m 2G \
  -kernel "$O/ifs.bin" -drive file="$O/disk-qemu.vmdk",if=ide \
  -netdev user,id=net0,hostfwd=tcp:127.0.0.1:2222-:22 -device virtio-net-pci,netdev=net0 \
  -device virtio-rng-pci -display none -vga none -serial "${SERIAL:-mon:stdio}"
