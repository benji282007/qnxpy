#!/bin/bash
# Helper: push build + examples to the QNX VM and run a command there.
#   tools/vm.sh push            copy build/x86_64, examples, tests to /tmp/qnxpy
#   QNX_SSH_KEY=key QNX_SSH_PORT=2222 QNX_HOST=127.0.0.1 (defaults shown / ~/.ssh/id_ed25519)
#   tools/vm.sh run 'cmd'       run a shell command on the VM
K=${QNX_SSH_KEY:-$HOME/.ssh/id_ed25519}
H=${QNX_HOST:-127.0.0.1}; P=${QNX_SSH_PORT:-2222}
S=(-i "$K" -p "$P" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=5)
cd "$(dirname "$0")/.."
case "$1" in
  push) ssh "${S[@]}" root@$H "mkdir -p /tmp/qnxpy" &&
        scp -q "${S[@]/-p/-P}" build/x86_64/* examples/*.py mcp/*.py mcp/sessions/*.calls tools/*.py demo.sh examples/sensor_c.c tools/loc.py $(ls tests/*.py 2>/dev/null) root@$H:/tmp/qnxpy/ ;;
  run)  shift; ssh "${S[@]}" root@$H "cd /tmp/qnxpy && export PYTHONPATH=/tmp/qnxpy PATH=/tmp/qnxpy:\$PATH; $*" ;;
esac
