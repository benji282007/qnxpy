#!/bin/sh
# Scripted demo for the video. Run on the QNX target from the qnxpy directory:
#   cd /tmp/qnxpy && PYTHONPATH=. sh demo.sh
# Press Enter to advance each step.
export PYTHONPATH=${PYTHONPATH:-.}
step() { printf '\n\033[1;36m== %s\033[0m\n' "$1"; printf '\033[2m(enter)\033[0m'; read _; }
run()  { printf '\033[1;33m# %s\033[0m\n' "$*"; sh -c "$*"; }

step "1. A QNX device written in 18 lines of Python"
run "uname -sr; python3 -V"
run "cat sensor.py | grep -v '^[[:space:]]*#' | sed '/^\"\"\"/,/^\"\"\"/d'"

step "2. Start it - /dev/sensor appears"
python3 sensor.py & SP=$!; sleep 1
run "ls -l /dev/sensor"

step "3. Plain shell tools use it like a driver"
run "cat /dev/sensor"
run "echo 30 > /dev/sensor; cat /dev/sensor; cat /dev/sensor"
run "echo bogus > /dev/sensor; echo exit=\$?"

step "4. Underneath: synchronous message passing (cat is REPLY-blocked on Python)"
cat > /tmp/slow.py <<'PY'
import qnxpy, time
for req in qnxpy.ResMgr("/dev/slow"):
    time.sleep(3); req.reply("done\n")
PY
python3 /tmp/slow.py & SL=$!; sleep 1
cat /dev/slow > /dev/null & CP=$!; sleep 0.5
run "pidin -p $CP -F '%a %N %J %B'; echo '(python pid: $SL)'"
wait $CP; kill $SL

step "5. The same sensor in C is 88 lines"
run "python3 loc.py sensor_c.c sensor.py"

step "6. An unmodified C program talks to a Python server (MsgSend + pulses)"
python3 echo_server.py & EP=$!; sleep 1
run "./qnxmsg qnxpy-demo 'hello from C'"
run "./qnxmsg -p qnxpy-demo 7 42"
run "./qnxmsg -p qnxpy-demo 1 0"
sleep 0.5

step "7. Crash safety: kill -9 the server, the kernel removes the path"
run "kill -9 $SP; sleep 0.3; ls /dev/sensor"

step "8. Same script on MicroPython - a new MicroPython port for QNX"
run "./micropython -c 'import sys; print(sys.platform, sys.implementation.version)'"
./micropython sensor.py & MP=$!; sleep 0.5
run "cat /dev/sensor; ls -l micropython qnxpy.so"
kill $MP; sleep 0.3

step "9. HIL test: mock the sensor and the devctl-driven heater in Python, test the real C thermostat"
run "python3 -m unittest -v test_thermostat 2>&1 | tail -9"

step "10. AI: an MCP server on the target lets an assistant mock hardware and test the C program"
run "python3 mcp_session.py -- python3 qnx_mcp.py --allow-write --allow-exec < thermostat.calls | grep -E '^# (BUG|is 0)|qnx_mock_set|qnx_run|exit_code' | sed 's|/tmp/qnxpy/||g; s|, \"/dev/sensor\", \"/dev/heater\"||' | cut -c1-110"

step "11. Numbers (QEMU/TCG emulation - compare rows, not absolutes)"
run "python3 bench.py | grep -v '^{'"

step "12. Test suites on target"
run "python3 -m unittest test_qnxpy test_micropython test_thermostat test_mcp 2>&1 | tail -3"
printf '\n\033[1;32mqnxpy - github.com/benji282007/qnxpy\033[0m\n'
