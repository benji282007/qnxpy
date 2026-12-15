# Codelab: Your first QNX resource manager in 20 lines of Python

> **Duration:** about 30 minutes for the codelab, plus 30–60 minutes of one-time setup if you
> don't have a QNX target yet.
> **Level:** you know Python. No QNX experience needed.

## Overview

On QNX, almost everything is a server that another process talks to with **messages**.
A *resource manager* is a server that owns a **path** such as `/dev/ser1`. When a program
calls `open()`, `read()` or `write()` on that path, the C library turns the call into
messages sent to the server. In this codelab you'll write one of those servers in Python,
and existing C programs will use it without knowing.

**What you'll build:** a fake temperature sensor at `/dev/sensor`. By the end, a real,
unmodified C program will be tested against it, which is hardware-in-the-loop testing with no hardware.

**What you'll learn:**
- how QNX turns `open`/`read`/`write` into messages (path manager → channel → server)
- the **SEND / RECEIVE / REPLY** blocking states, seen live with `pidin`
- how to return proper `errno` values to C clients
- raw `MsgSend` and **pulses** between C and Python
- what QNX does when a server crashes
- running the same code on CPython and MicroPython

**What you'll need:**

| | |
|---|---|
| QNX SDP 8.0 | [Free non-commercial licence](https://www.qnx.com/products/everywhere/) from myQNX, installed with the QNX Software Center to `~/qnx800` |
| A Linux x86_64 shell | Native Linux, or a Docker container. On Apple Silicon: `docker run --platform linux/amd64 …` with Rosetta enabled, and **volume-mount your work folder** so the Mac and the container share files |
| QEMU | `sudo apt install qemu-system-x86` or `brew install qemu`, on the machine that runs the VM |
| An SSH key | `ssh-keygen -t ed25519` if `~/.ssh/id_ed25519.pub` doesn't exist |
| About 2 GB of disk | |

---

## 0. Set up a target (one-time, ~30 min)

You'll use two terminals: **HOST** (your Linux shell, or the Mac) and **QNX** (logged in to the VM).

**HOST:** build qnxpy and a QEMU image that includes Python. On Apple Silicon, run these in
the x86_64 container:

```bash
source ~/qnx800/qnxsdp-env.sh
cd ~ && git clone https://github.com/benji282007/qnxpy && cd ~/qnxpy
./build.sh                 # qnxpy.so + C tools             -> build/x86_64/
./build-micropython.sh     # MicroPython with `qnx` module  -> build/x86_64/micropython

mkdir -p ~/vm && cd ~/vm
mkqnximage --type=qemu --arch=x86_64 --python=yes --ssh-ident=$HOME/.ssh/id_ed25519.pub \
           --data-size=600 --data-inodes=60000 --build
```

**HOST, in a second terminal:** boot it in the foreground and leave it running. On Apple
Silicon this runs on the Mac, not in the container.

```bash
QNX_IMG=~/vm/output ~/qnxpy/tools/run-qemu.sh
```

Under software emulation (TCG), boot takes about 10–60 seconds. Wait for the `login:` prompt.

**HOST, back in the first terminal:** copy qnxpy over.

```bash
cd ~/qnxpy
ssh -p 2222 root@localhost mkdir -p /tmp/qnxpy
scp -P 2222 build/x86_64/* examples/* tools/loc.py tools/bench.py root@localhost:/tmp/qnxpy/
ssh -p 2222 root@localhost
```

**QNX:**

```console
# cd /tmp/qnxpy && export PYTHONPATH=/tmp/qnxpy
# python3 -c "import qnxpy; print(qnxpy.__version__)"
0.1.0
```

✅ **Checkpoint:** you're logged in to QNX, and `import qnxpy` works.

> `run-qemu.sh` uses `-snapshot`, so files you copy are lost when QEMU restarts.
> Run the `scp` again after a reboot.

## 1. Five lines: `/dev/hello` (5 min)

**QNX:**

```console
# cat > hello.py <<'EOF'
import qnxpy

for req in qnxpy.ResMgr("/dev/hello"):
    req.reply("hello from Python\n")
EOF
# python3 hello.py &
# cat /dev/hello
hello from Python
# ls -l /dev/hello
crw-rw-rw-  1 root root 0, 1 ... /dev/hello
```

That's a real QNX resource manager. `cat` is an ordinary C program, and it has no idea Python
is involved.

### What just happened?

1. `ResMgr("/dev/hello")` asked the **process manager** (`procnto`) to route the path
   `/dev/hello` to a channel this process owns.
2. `cat` called `open("/dev/hello")`. The C library asked the process manager who owns
   that path, then sent an *open* message to your channel. qnxpy answered it in C with
   QNX's standard `iofunc` layer, which also checks permissions.
3. `cat` called `read()`, which sent a *read* message. qnxpy's C layer **didn't reply
   yet**. It handed you a `Request` and left the client blocked.
4. `req.reply(...)` sent the bytes back with `MsgReply()`, and `cat` woke up.

**Why does `cat` print the text only once?** `req.reply(content)` treats `content` as the *whole
file*. qnxpy slices it at the client's file offset, so the second `read()` gets 0 bytes,
which is end-of-file. To send endless data instead, use `req.reply_stream(chunk)`.

### See the message passing

Make a deliberately slow server:

```console
# cat > slow.py <<'EOF'
import qnxpy, time
for req in qnxpy.ResMgr("/dev/slow"):
    time.sleep(3)
    req.reply("done\n")
EOF
# python3 slow.py & SLOW=$!
# cat /dev/slow & sleep 1; pidin -p $! -F "%a %N %J %B"
     pid name   STATE   Blocked
62337046 cat    REPLY   62324757          <- blocked on the Python process ($SLOW)
done
```

> **The three blocking states**
> - **SEND-blocked:** I sent a message, and the server hasn't received it yet.
> - **RECEIVE-blocked:** I'm a server waiting for work. Try `pidin -p $SLOW` while nothing is reading.
> - **REPLY-blocked:** the server has my message, and I'm waiting for its answer.
>
> A blocked client uses no CPU, and the kernel knows exactly who it's waiting for.
> This is synchronous message passing, the heart of QNX.

**Clean up:**

```console
# slay -f python3; ls /dev/hello /dev/slow
ls: /dev/hello: No such file or directory
ls: /dev/slow: No such file or directory
```

✅ **Checkpoint:** you created a device, read it with `cat`, and saw `cat` REPLY-blocked on Python.

## 2. A sensor that reads and writes (5 min)

Use the copied example `sensor.py` (shown here without comments):

```python
try:
    import qnxpy as qnx          # CPython 3.13 shipped with QNX SDP 8.0
except ImportError:
    import qnx                   # MicroPython built with the qnx module

temp, target = 21.5, 21.5

for req in qnx.ResMgr("/dev/sensor"):
    if req.kind == "read":
        if req.offset == 0:                  # a new read, not cat's EOF probe
            temp += (target - temp) * 0.5    # drift toward the target
        req.reply("%.2f\n" % temp)
    elif req.kind == "write":
        try:
            target = float(req.text)
            req.reply()                      # accept all bytes
        except ValueError:
            req.error(22)                    # EINVAL
```

```console
# python3 sensor.py &
# cat /dev/sensor
21.50
# echo 30 > /dev/sensor
# cat /dev/sensor
25.75
# echo bogus > /dev/sensor; echo $?
1
# python3 -c "open('/dev/sensor','w').write('bogus')"
...
OSError: [Errno 22] Invalid argument
```

`req.error(errno)` replies with `MsgError()`. The client's `write()` returns -1 with that
`errno`, exactly as if a C driver had refused it.

How big is that compared with C? The same sensor written against the C resource-manager
API is in `sensor_c.c`:

```console
# python3 loc.py sensor_c.c sensor.py
   88 lines of code  sensor_c.c
   16 lines of code  sensor.py
```

> **Try it:** pass `events=True` to `ResMgr(...)`. You'll then also get `"open"` and `"close"`
> requests (no reply needed), and `rm.open_count` tells you how many are open.

✅ **Checkpoint:** `/dev/sensor` accepts writes, and invalid input reaches the client as EINVAL.
Leave it running for step 4.

## 3. Talking to C with messages and pulses (5 min)

Resource managers use the POSIX file API. Many QNX services skip files and exchange raw
messages instead. `echo_server.py` registers a **name** with `name_attach()`:

```python
with qnx.Channel("qnxpy-demo") as ch:        # name_attach("qnxpy-demo")
    for msg in ch:
        if isinstance(msg, qnx.Pulse):
            say("pulse code=%d value=%d" % (msg.code, msg.value))
            if msg.code == 1:
                break
            continue
        text = msg.data.rstrip(b"\0").decode()
        say("pid %d sent %r" % (msg.pid, text))
        msg.reply(b"python got: " + text.upper().encode() + b"\0")
```

`qnxmsg` is a 40-line C program that uses only `name_open()`, `MsgSend()` and
`MsgSendPulse()`, and knows nothing about Python. Its lines and the server's lines interleave
in your terminal:

```console
# python3 echo_server.py &
listening as 'qnxpy-demo'
# ./qnxmsg qnxpy-demo "hello from C"
pid 958486 sent 'hello from C'                      <- server
reply (25 bytes): python got: HELLO FROM C         <- client (24 chars + the NUL it sent back)
# ./qnxmsg -p qnxpy-demo 7 42
pulse sent                                          <- client: it doesn't wait for a reply
pulse code=7 value=42                               <- server
# ./qnxmsg -p qnxpy-demo 1 0                        # code 1 stops this server
```

A **pulse** is QNX's non-blocking notification: a code (0–127 for applications) plus a
32-bit value. Interrupt handlers and timers deliver events this way.

Python can be the client too, and so can a C server:

```python
c = qnxpy.open("qnxpy-demo")                  # name_open
print(c.send(b"hi"))                          # MsgSend: blocks until the reply
c.pulse(1)                                    # MsgSendPulse
status, data = c.send(b"hi", raw=True)        # for C servers that reply EOK + data
```

✅ **Checkpoint:** a plain C program got a reply from Python, and a C pulse woke the Python loop.

## 4. Crash safety: what happens when Python dies? (3 min)

`sensor.py` from step 2 is still running:

```console
# slay -s KILL -f python3          # kill -9 every python3
# ls /dev/sensor
ls: /dev/sensor: No such file or directory
```

The process manager owns the path-to-channel mapping, so when the process dies, the path
disappears at once. Clients that were blocked on it get an error instead of hanging:

```console
# python3 slow.py & SLOW=$!
# cat /dev/slow &                  # REPLY-blocked for 3 s...
# kill -9 $SLOW                    # ...kill the server meanwhile
cat: /dev/slow: No such process
```

That's a property of QNX, not of qnxpy. Restart the server, and clients reconnect on their
next `open()`.

qnxpy adds its own guarantees for answers you *forget* to give:
- If your loop takes the next request without answering the previous one, the previous client gets `EIO`.
- If a received `Message` is garbage-collected unanswered, its sender gets `EIO`.
- If a client times out or is interrupted while a `Channel` server holds its message,
  the client is released with EINTR. Your later `reply()` simply returns `False`.

A handler that never returns (an infinite loop, say) still blocks its client. Keep handlers short.

✅ **Checkpoint:** killing the server removed the device and released the blocked client.

## 5. Same code, MicroPython (3 min)

The `micropython` binary you built includes the same API as the module `qnx`, and `sensor.py`
tries both imports:

```console
# ./micropython sensor.py &
# cat /dev/sensor
21.50
# slay -f micropython
```

Why bother? On the same emulated target:
- MicroPython has `/dev/sensor` up about 25 ms after launch, against about 110 ms for CPython.
  Most of that gap is interpreter startup; `import qnxpy` itself costs about 5–10 ms.
- MicroPython uses about 4.3 MB of memory instead of 11.6 MB.
- A C client's round trip is 37 µs, against 63 µs for CPython.

For a small board, or a device that must appear early at boot, that matters.

✅ **Checkpoint:** the same file ran unchanged on two interpreters.

## 6. Hardware-in-the-loop testing without hardware (5 min)

This is the reason qnxpy exists. `thermostat.c` is a "production" C program:

```c
int fd = open(dev, O_RDONLY);           // /dev/sensor in production
read(fd, buf, sizeof buf - 1);
printf("%.1f %s\n", t, t < 19.0 ? "HEAT_ON" : t > 21.0 ? "HEAT_OFF" : "HOLD");
```

`test_thermostat.py` mocks the device at `/dev/mock-sensor`, so it doesn't collide with a real
sensor. It then drives every case, including a dead sensor:

```python
class MockSensor:
    def __init__(self, path):
        self.reading = "20.0"
        self.rm = qnxpy.ResMgr(path)
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        for req in self.rm:
            if self.reading is None:
                req.error(errno.EIO)            # simulate a dead sensor
            else:
                req.reply(self.reading + "\n")

def test_cold_turns_heat_on(self):
    self.sensor.reading = "15.2"
    self.assertEqual(self.run_thermostat().stdout.strip(), "15.2 HEAT_ON")
```

```console
# python3 -m unittest -v test_thermostat
test_cold_turns_heat_on (test_thermostat.ThermostatTest.test_cold_turns_heat_on) ... ok
test_comfortable_holds (test_thermostat.ThermostatTest.test_comfortable_holds) ... ok
test_hot_turns_heat_off (test_thermostat.ThermostatTest.test_hot_turns_heat_off) ... ok
test_sensor_failure_is_reported (test_thermostat.ThermostatTest.test_sensor_failure_is_reported) ... ok
```

The C binary was not modified, recompiled or linked against anything. It just opened a path.

✅ **Checkpoint:** a C program was tested against a Python device, including a failure case.

## 🎉 Congratulations

You wrote QNX resource managers and message-passing servers in Python, and you saw the five
ideas that make QNX tick:

1. **Paths are routed to servers** by the process manager.
2. **I/O is messages:** `read()` is a MsgSend that the server answers with MsgReply.
3. **SEND / RECEIVE / REPLY** blocking states, visible in `pidin`.
4. **Pulses** for non-blocking notifications.
5. **Crash containment:** a dead server's path vanishes, and its clients are released.

### Troubleshooting

| Symptom | Fix |
|---|---|
| `PermissionError: … PROCMGR_AID_PATHSPACE` | Registering a path needs root; log in as `root`. |
| `ModuleNotFoundError: No module named 'qnxpy'` | `export PYTHONPATH=/tmp/qnxpy` |
| `name_open: No such file or directory` | The named server isn't running (check `jobs`). |
| `ssh: connection refused` | The VM is still booting, or `--ssh-ident` pointed at the wrong key. |
| Files gone after restarting QEMU | `-snapshot` discards writes; run the `scp` again. |
| A device is still there after Ctrl-C | Another background server owns it: `slay -f python3`. |
| `cat` hangs | Your handler hasn't answered; look at the handler, or `pidin -p <cat pid>`. |

### Exercises

1. Make `/dev/sensor` return JSON, and have the C thermostat parse a field.
2. Use `reply_stream()` for an endless `/dev/random-walk` that `head -c 100` can read.
   *Hint:* `req.reply_stream(("%.2f\n" % v).encode())` on every read, ignoring `req.offset`.
3. Use `events=True` to log which pids open your device.
4. Run two servers: a Python `Channel` that a C program pulses once a second, and the
   sensor that serves the last value received.

### Where to go next

- **Limits:** Python adds tens of microseconds per message and isn't hard real-time. Use it
  for test fixtures, prototypes, tooling and slow control paths, and keep 1 kHz control
  loops in C.
- **Reference:** the API section of the [README](../README.md), and QNX's
  [resource manager guide](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.resmgr/topic/about.html).
