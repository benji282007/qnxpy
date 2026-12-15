#!/bin/bash
# Helper: push build + examples to the QNX VM and run a command there.
#   tools/vm.sh push            copy build/x86_64, examples, tests to /tmp/qnxpy
#   tools/vm.sh run 'cmd'       run a shell command on the VM
K=${QNX_SSH_KEY:-$HOME/qnxwork/ssh/qnx_ed25519}
S=(-i "$K" -p 2222 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=5)
cd "$(dirname "$0")"
case "$1" in
  push) ssh "${S[@]}" root@127.0.0.1 "mkdir -p /tmp/qnxpy" &&
        scp -q "${S[@]/-p/-P}" build/x86_64/* examples/*.py tools/*.py demo.sh examples/sensor_c.c $(ls tests/*.py 2>/dev/null) root@127.0.0.1:/tmp/qnxpy/ ;;
  run)  shift; ssh "${S[@]}" root@127.0.0.1 "cd /tmp/qnxpy && export PYTHONPATH=/tmp/qnxpy PATH=/tmp/qnxpy:\$PATH; $*" ;;
esac
