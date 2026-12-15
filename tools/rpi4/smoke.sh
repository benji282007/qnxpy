# qnxpy aarch64 smoke test (ksh), run at boot from the image.
B=/proc/boot; MP=$B/micropython; P=0; F=0
ok()  { P=$((P+1)); echo "PASS  $1"; }
bad() { F=$((F+1)); echo "FAIL  $1 ($2)"; }
check() { if [ "$2" = "$3" ]; then ok "$1"; else bad "$1" "got '$2', want '$3'"; fi; }
waitpath() { i=0; while [ ! -e "$1" ] && [ $i -lt 100 ]; do sleep 0.1; i=$((i+1)); done; }
cd /tmp
echo "== qnxpy aarch64 smoke test on $(uname -sr) $(uname -m)"
check "micropython runs, sys.platform"  "$($MP -c 'import sys, qnx; print(sys.platform)')" "qnx"

$MP $B/sensor.py & S=$!; waitpath /dev/sensor
check "sensor.py: cat /dev/sensor"       "$(cat /dev/sensor)" "21.50"
echo 30 > /dev/sensor
check "sensor.py: write then read"       "$(cat /dev/sensor)" "25.75"
if echo bogus > /dev/sensor 2>/dev/null; then bad "sensor.py: bad write gives EINVAL" "write succeeded"; else ok "sensor.py: bad write gives EINVAL"; fi
kill -9 $S; sleep 0.3
if [ -e /dev/sensor ]; then bad "kill -9 removes /dev/sensor" "still there"; else ok "kill -9 removes /dev/sensor"; fi

$MP $B/echo_server.py > /tmp/es.out & E=$!; i=0; while ! grep -q listening /tmp/es.out 2>/dev/null && [ $i -lt 100 ]; do sleep 0.1; i=$((i+1)); done
check "C MsgSend -> MicroPython server"  "$($B/qnxmsg qnxpy-demo hi | grep -c 'python got: HI')" "1"
$B/qnxmsg -p qnxpy-demo 1 0 >/dev/null; wait $E
check "C pulse stops the server (exit)"  "$?" "0"

$MP $B/mp_reverse.py & R=$!; sleep 1
check "MicroPython client <-> server, 100 KB, error" "$($MP $B/mp_client.py)" "client-ok"
kill -9 $R

check "GC while a thread is REPLY-blocked" "$($MP $B/mp_gc.py)" "gc-ok"

$MP $B/mp_drop.py & D=$!; sleep 1
check "dropped message answered with EIO" "$($MP $B/mp_eio.py)" "errno 5"
kill -9 $D

$MP $B/mock_sensor.py & MS=$!; $MP $B/mock_heater.py & MH=$!; waitpath /dev/msensor; waitpath /dev/mheater
check "HIL: thermostat 18.0 -> HEAT_ON"   "$($B/thermostat /dev/msensor /dev/mheater; echo rc=$?)" "18.0 HEAT_ON
rc=0"
check "HIL: heater got devctl on"         "$(cat /dev/mheater)" "1"
echo ERR > /dev/msensor
check "HIL: garbage -> FAULT, exit 5"     "$($B/thermostat /dev/msensor /dev/mheater 2>/dev/null; echo rc=$?)" "FAULT HEAT_OFF
rc=5"
check "HIL: heater switched off"          "$(cat /dev/mheater)" "0"
check "HIL: old v1 build heats on garbage" "$($B/thermostat_v1 /dev/msensor /dev/mheater 2>/dev/null)" "0.0 HEAT_ON"
kill -9 $MS $MH
echo "== aarch64 smoke: $P passed, $F failed"
