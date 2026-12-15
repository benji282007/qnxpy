# Codelab: Your first QNX resource manager in 18 lines of Python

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
- letting an AI assistant test the target safely through MCP

**Where you'll end up** (real output from the
[committed walkthrough](results/codelab-walkthrough-x86_64.txt) on QNX 8.0):

```console
# cat /dev/hello                              # step 1: a path served by 3 lines of Python
hello from Python
# pidin -p 121384983 -F '%a %N %J %B'         # step 1: cat is REPLY-blocked on your Python pid
     pid name               STATE          Blocked
121384983 cat                REPLY          121372694
# python3 -m unittest test_thermostat         # step 6: a real C program vs. mocked hardware
Ran 7 tests in 1.742s
OK
```

> **Already have a QNX 8.0 target with Python and SSH?** In step 0, run only the `build.sh` /
> `build-micropython.sh` lines and the copy part, then start at
> [step 1](#1-three-lines-devhello-5-min), about 30 minutes in all.

**What you'll need:**

| | |
|---|---|
| QNX SDP 8.0 | [Free non-commercial licence](https://www.qnx.com/products/everywhere/) from myQNX, installed with the QNX Software Center to `~/qnx800` |
| A Linux x86_64 shell | Ubuntu 22.04 or similar, native or in Docker (see the Apple Silicon note in step 0), with `sudo apt install build-essential git python3` for the MicroPython build |
| QEMU | `sudo apt install qemu-system-x86` or `brew install qemu`, on the machine that runs the VM |
| An SSH key | `ssh-keygen -t ed25519` if `~/.ssh/id_ed25519.pub` doesn't exist |
| About 2 GB of disk | |

---

## 0. Set up a target (one-time, 30–60 min)

You'll use two terminals: **HOST** (your Linux shell, or the Mac) and **QNX** (logged in to the VM).

> **On Windows:** install WSL2 with Ubuntu (`wsl --install -d Ubuntu-22.04` in an admin
> PowerShell, then reboot), and follow the Linux path below entirely inside it, QEMU included
> (`sudo apt install qemu-system-x86`). No Docker needed.

> **On Apple Silicon:** the QNX Software Center and the SDP's tools need Linux
> x86_64, so run the build steps below in an amd64 container that shares your folders, your
> licence (`~/.qnx`) and your SSH key with the Mac:
>
> ```bash
> docker run -it --platform linux/amd64 --name qnx-build \
>   -v ~/qnx800:/root/qnx800 -v ~/.qnx:/root/.qnx -v ~/.ssh:/root/.ssh:ro \
>   -v ~/qnxpy:/root/qnxpy -v ~/vm:/root/vm ubuntu:22.04
> apt update && apt install -y build-essential git python3 openssh-client
> ```
>
> Later, re-enter the same container with `docker start -ai qnx-build`.
>
> Install the SDP with the Software Center's Linux command-line installer inside the container
> (into `/root/qnx800`), or on any Linux machine and copy `~/qnx800` over. Booting QEMU and
> `ssh`/`scp` then run on the Mac (`brew install qemu`), where `~/qnxpy` and `~/vm` are the
> same folders.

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

`./build.sh` takes under a minute; `./build-micropython.sh` about 3–5 minutes the first time
(it clones and builds MicroPython); `mkqnximage` about 2–5 minutes.
**Checkpoint:** `ls ~/qnxpy/build/x86_64` lists `qnxpy.so`, `micropython`, `qnxmsg`,
`thermostat_v1` and `speedmon`, and `~/vm/output` has `ifs.bin` and `disk-qemu.vmdk`.

**HOST, in a second terminal:** boot it in the foreground and leave it running. On Apple
Silicon this runs on the Mac, not in the container.

```bash
QNX_IMG=~/vm/output ~/qnxpy/tools/run-qemu.sh
```

Under software emulation (TCG), boot takes about 10–60 seconds; on Linux with KVM
(`/dev/kvm` writable, which `run-qemu.sh` detects) it takes a few seconds. Wait for the `login:` prompt.

**HOST, back in the first terminal:** first check that the target answers. This fails fast if
the VM or the key is wrong:

```bash
ssh -p 2222 root@localhost uname -a      # expect: QNX qnx 8.0.0 ... x86_64
```

Then copy qnxpy over.

```bash
cd ~/qnxpy
ssh -p 2222 root@localhost mkdir -p /tmp/qnxpy
scp -P 2222 build/x86_64/* examples/* mcp/*.py mcp/sessions/* tools/loc.py tools/bench.py root@localhost:/tmp/qnxpy/
ssh -p 2222 root@localhost
```

**QNX:**

```sh
cd /tmp/qnxpy && export PYTHONPATH=/tmp/qnxpy
python3 -c "import qnxpy; print(qnxpy.__version__)"
```

You should see:

```text
0.1.0
```

✅ **Checkpoint:** you're logged in to QNX, and `import qnxpy` works.

> `run-qemu.sh` uses `-snapshot`, so files you copy are lost when QEMU restarts.
> Run the `scp` again after a reboot.

## 1. Three lines: `/dev/hello` (5 min)

> **How to read the blocks:** `sh` blocks are commands to paste as they are; `text` blocks
> are the output you should see.

**QNX:** paste this whole block:

```sh
cat > hello.py <<'EOF'
import qnxpy

for req in qnxpy.ResMgr("/dev/hello"):
    req.reply("hello from Python\n")
EOF
python3 hello.py & sleep 1      # under emulation, give it a moment to register
cat /dev/hello
ls -l /dev/hello
```

You should see:

```text
hello from Python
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

This is a **deferred reply**: the C handler returns `_RESMGR_NOREPLY`, so the kernel keeps `cat`
REPLY-blocked until Python calls `MsgReply()`. Every qnxpy server works this way.

**Why does `cat` print the text only once?** `req.reply(content)` treats `content` as the *whole
file*. qnxpy slices it at the client's file offset, so the second `read()` gets 0 bytes,
which is end-of-file. To send endless data instead, use `req.reply_stream(chunk)`.

### See the message passing

Make a deliberately slow server:

```sh
cat > slow.py <<'EOF'
import qnxpy, time
for req in qnxpy.ResMgr("/dev/slow"):
    if req.offset == 0:        # only the first read is slow, not cat's EOF read
        time.sleep(3)
    req.reply("done\n")
EOF
python3 slow.py & SLOW=$!; sleep 1
cat /dev/slow & sleep 1; pidin -p $! -F "%a %N %J %B"
```

You should see `cat` REPLY-blocked on the Python process, then its output:

```text
     pid name   STATE   Blocked
62337046 cat    REPLY   62324757          <- blocked on the Python process ($SLOW)
done
```

> **The three blocking states**
> - **SEND-blocked:** I sent a message, and the server hasn't received it yet.
> - **RECEIVE-blocked:** I'm a server waiting for work (you'll see it next).
> - **REPLY-blocked:** the server has my message, and I'm waiting for its answer.
>
> A blocked client uses no CPU, and the kernel knows exactly who it's waiting for.
> This is synchronous message passing, the heart of QNX.

Now that `cat` has its answer, look at the server itself:

```sh
pidin -p $SLOW -F "%a %N %J"
```

You should see it waiting for work:

```text
     pid name               STATE
62324757 python3            RECEIVE
```

**Clean up:**

```sh
slay -f python3; sleep 0.5; ls /dev/hello /dev/slow
```

You should see:

```text
ls: /dev/hello: No such file or directory
ls: /dev/slow: No such file or directory
```

✅ **Checkpoint:** you created a device, read it with `cat`, and saw `cat` REPLY-blocked on Python.

## 2. A sensor that reads and writes (5 min)

Use the copied example `sensor.py` (docstring omitted):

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
            if not -50 <= float(req.text) <= 150:    # also rejects nan and inf
                raise ValueError
            target = float(req.text)
            req.reply()                      # accept all bytes
        except ValueError:
            req.error(22)                    # EINVAL
```

```sh
python3 sensor.py & sleep 1
cat /dev/sensor
echo 30 > /dev/sensor
cat /dev/sensor
echo bogus > /dev/sensor 2>/dev/null; echo $?    # the shell's own error message hidden
python3 -c "open('/dev/sensor','w').write('bogus')"
```

You should see:

```text
21.50
25.75
1
...
OSError: [Errno 22] Invalid argument
```

`req.error(errno)` replies with `MsgError()`. The client's `write()` returns -1 with that
`errno`, exactly as if a C driver had refused it.

How big is that compared with C? The same sensor written against the C resource-manager
API is in `sensor_c.c`:

```sh
python3 loc.py sensor_c.c sensor.py
```

You should see:

```text
   89 lines of code  sensor_c.c
   18 lines of code  sensor.py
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

```sh
python3 echo_server.py & sleep 1
./qnxmsg qnxpy-demo "hello from C"
./qnxmsg -p qnxpy-demo 7 42
./qnxmsg -p qnxpy-demo 1 0                        # code 1 stops this server
```

You should see:

```text
listening as 'qnxpy-demo'
pid 958486 sent 'hello from C'                      <- server
reply (25 bytes): python got: HELLO FROM C         <- client (24 chars + the NUL it sent back)
pulse sent                                          <- client: it doesn't wait for a reply
pulse code=7 value=42                               <- server
pulse sent
pulse code=1 value=0
```

A **pulse** is QNX's non-blocking notification: a code (0–127 for applications) plus a
32-bit value. Interrupt handlers and timers deliver events this way.

Python can be the client too. Restart the server and talk to it from Python:

```sh
python3 echo_server.py & sleep 1
python3 -c "import qnxpy; c=qnxpy.open('qnxpy-demo'); print(c.send(b'hi')); c.pulse(1)"
```

You should see (`open` is `name_open`, `send` is `MsgSend`, `pulse` is `MsgSendPulse`):

```text
listening as 'qnxpy-demo'
pid 214978584 sent 'hi'
b'python got: HI\x00'
pulse code=1 value=0
```

For C servers that reply `EOK` plus data, use `status, data = c.send(b"hi", raw=True)`.

✅ **Checkpoint:** a plain C program got a reply from Python, and a C pulse woke the Python loop.

## 4. Crash safety: what happens when Python dies? (3 min)

`sensor.py` from step 2 is still running:

```sh
slay -s KILL -f python3; sleep 0.5   # kill -9 every python3
ls /dev/sensor
```

You should see:

```text
ls: /dev/sensor: No such file or directory
```

The process manager owns the path-to-channel mapping, so when the process dies, the path
disappears at once. Clients that were blocked on it get an error instead of hanging:

```sh
python3 slow.py & SLOW=$!; sleep 1
cat /dev/slow & sleep 1          # REPLY-blocked for 3 s...
kill -9 $SLOW                    # ...kill the server meanwhile
```

You should see:

```text
cat: /dev/slow: No such process
```

That's a property of QNX, not of qnxpy. Restart the server, and clients reconnect on their
next `open()`.

qnxpy adds its own guarantees for answers you *forget* to give:
- If your loop takes the next request without answering the previous one, the previous client gets `EIO`.
- If a received `Message` is garbage-collected unanswered, its sender gets `EIO`.
- If a client times out or is interrupted while a CPython `Channel` server holds its message
  and has gone back to `receive()`, the client is released with EINTR. Your later `reply()`
  simply returns `False`.

If a handler never answers, its client stays blocked, even if the client has a timeout. Keep
handlers short (the README's Limitations section explains why).

✅ **Checkpoint:** killing the server removed the device and released the blocked client.

## 5. Same code, MicroPython (3 min)

The `micropython` binary you built includes the same API as the module `qnx`, and `sensor.py`
tries both imports:

```sh
./micropython sensor.py & sleep 1
cat /dev/sensor
slay -f micropython
```

You should see:

```text
21.50
```

Why bother? On the same emulated target:
- MicroPython has `/dev/sensor` up about 25 ms after launch, against about 110 ms for CPython.
  Most of that gap is interpreter startup; `import qnxpy` itself costs about 5–10 ms.
- MicroPython uses about 4.3 MB of memory instead of 11.6 MB.
- A C client's round trip is 37 µs, against 63 µs for CPython.

For a small board, or a device that must appear early at boot, that matters.

✅ **Checkpoint:** the same file ran unchanged on two interpreters.

## 6. Hardware-in-the-loop testing without hardware (5 min)

This is the reason qnxpy exists. `thermostat.c` is a "production" C program. It reads a
sensor and switches a heater relay with `devctl()`, the way QNX drivers are controlled:

```c
int fd = open(dev, O_RDONLY);                       // the sensor
read(fd, buf, sizeof buf - 1);
...
int on = 1;
devctl(hfd, DCMD_HEATER_SET, &on, sizeof on, NULL); // the heater: __DIOT(_DCMD_MISC, 0x42, int)
```

`qnxmock.py` turns "mock a device" into a few lines. `MockDevice` serves a path from a
background thread, records what the program wrote or sent, and can inject failures.
`test_thermostat.py` mocks **both** devices:

```python
from qnxmock import MockDevice

DCMD_HEATER_SET = 0x80000000 | (4 << 16) | (0x05 << 8) | 0x42   # same as the C macro

class ThermostatTest(unittest.TestCase):
    def setUp(self):
        self.sensor = MockDevice("/dev/mock-sensor", read="20.0\n")
        self.heater = MockDevice("/dev/mock-heater")
        self.heater.devctl[DCMD_HEATER_SET] = None         # accept the command
        ...

    def test_cold_turns_heat_on(self):
        self.sensor.read = "15.2\n"
        self.assertEqual(self.run_thermostat().stdout.strip(), "15.2 HEAT_ON")
        self.assertEqual(self.heater_commands(), [1])       # the relay was switched on

    def test_sensor_failure_is_reported(self):
        self.sensor.fail = errno.EIO                          # simulate a dead sensor
        ...
```

```sh
python3 -m unittest -v test_thermostat
```

You should see:

```text
test_cold_turns_heat_on (test_thermostat.ThermostatTest.test_cold_turns_heat_on) ... ok
test_comfortable_holds (test_thermostat.ThermostatTest.test_comfortable_holds) ... ok
test_garbage_reading_is_fail_safe (test_thermostat.ThermostatTest.test_garbage_reading_is_fail_safe) ... ok
test_heater_failure_is_reported (test_thermostat.ThermostatTest.test_heater_failure_is_reported) ... ok
test_hot_turns_heat_off (test_thermostat.ThermostatTest.test_hot_turns_heat_off) ... ok
test_sensor_failure_is_reported (test_thermostat.ThermostatTest.test_sensor_failure_is_reported) ... ok
test_v1_turned_the_heater_on_for_garbage (test_thermostat.ThermostatTest.test_v1_turned_the_heater_on_for_garbage) ... ok

----------------------------------------------------------------------
Ran 7 tests in 1.742s

OK
```

The C binary was not modified, recompiled or linked against anything. It just opened two paths.

> **devctl in your own servers:** `ResMgr(path, devctl=True)` delivers `devctl()` calls as
> requests with `req.kind == "devctl"`, `req.dcmd` and `req.data`. Answer with
> `req.reply(data, ret=0)` or `req.error(errno)`. Without `devctl=True`, QNX's default
> handling applies; Python's own `open()` sends a terminal `devctl` to check `isatty()`, so
> handlers that opt in should refuse unknown commands with `ENOTTY`, as `MockDevice` does.

✅ **Checkpoint:** a C program was tested against two Python devices, including failure cases.

## 7. Let an AI assistant test the target (5 min)

Step 6's last two tests guard against a real bug that was found this way. `qnx_mcp.py` is
a [Model Context Protocol](https://modelcontextprotocol.io) server built on qnxpy: it gives an
assistant tools to read devices, send `devctl`s, see blocking states, **create mock devices**
and run programs, all on the live target. First replay a scripted session without an
assistant. `mcp_session.py` is a tiny MCP client that sends the tool calls listed in
`thermostat.calls`, the same calls an assistant would make:

```sh
python3 mcp_session.py -- python3 qnx_mcp.py --allow-write --allow-exec < thermostat.calls | less
```

You should see:

```text
connected to qnx-mcp 0.1.0, 14 tools: qnx_system_info, qnx_list_devices, qnx_read, ...
...
>>> qnx_mock_set {"path": "/dev/sensor", "fail_errno": null, "read": "ERR\n"}
<<< {"path": "/dev/sensor", "read": "ERR\n", "fail": null}
>>> qnx_run {"argv": ["/tmp/qnxpy/thermostat_v1", "/dev/sensor", "/dev/heater"]}
<<< {"exit_code": 0, "stdout": "0.0 HEAT_ON\n", "stderr": ""}
```

`thermostat_v1` parsed the reading with `atof()`, so a sensor reporting `ERR` became 0.0 °C,
and the heater was switched **on** while the program reported success. Look at `thermostat.c`
for the fix (strict `strtod`, implausible values fail safe) and at the end of the session for
its verification.

Now connect a real assistant. On your workstation, add this to your MCP client's config
(`claude_desktop_config.json` for Claude Desktop, `.mcp.json` for Claude Code,
`.cursor/mcp.json` for Cursor):

```json
{ "mcpServers": { "qnx": { "command": "ssh", "args": ["-p", "2222", "root@localhost",
  "cd /tmp/qnxpy && PYTHONPATH=. python3 qnx_mcp.py --allow-write --allow-exec"] } } }
```

and ask: *"Mock /dev/sensor and /dev/heater, run /tmp/qnxpy/thermostat_v1 against them, and
look for readings that make it unsafe."* Without the flags the server is read-only. Try
*"Which processes are REPLY-blocked right now, and on whom?"* while a client is waiting: on
QNX run `python3 slow.py & sleep 1; cat /dev/slow &`, then ask within 3 s.

✅ **Checkpoint:** you replayed an MCP test session against a live QNX system and, if you
connected an assistant, let it explore the target itself.

## 🎉 Congratulations

You wrote QNX resource managers and message-passing servers in Python, and you saw the five
ideas that make QNX tick:

1. **Paths are routed to servers** by the process manager.
2. **I/O is messages:** `read()` is a MsgSend that the server answers with MsgReply.
3. **SEND / RECEIVE / REPLY** blocking states, visible in `pidin`.
4. **Pulses** for non-blocking notifications.
5. **Crash containment:** a dead server's path vanishes, and its clients are released.

And you gave an AI assistant safe, scoped access to all of it.

### Troubleshooting

| Symptom | Fix |
|---|---|
| `PermissionError: … PROCMGR_AID_PATHSPACE` | Registering a path needs root; log in as `root`. |
| `ModuleNotFoundError: No module named 'qnxpy'` | `export PYTHONPATH=/tmp/qnxpy` |
| `name_open: No such file or directory` | The named server isn't running (check `jobs`). |
| `mkqnximage: command not found` (or `qcc`) | `source ~/qnx800/qnxsdp-env.sh` in that shell first. |
| `ssh: connection refused` | The VM is still booting, or `--ssh-ident` pointed at the wrong key. |
| `REMOTE HOST IDENTIFICATION HAS CHANGED` | You rebuilt the image: `ssh-keygen -R "[localhost]:2222"` |
| `cat: /dev/x: No such file or directory` right after `python3 x.py &` | The server hasn't registered yet; `sleep 1` first. |
| Files gone after restarting QEMU | `-snapshot` discards writes; run the `scp` again. |
| A device is still there after Ctrl-C | Another background server owns it: `slay -f python3`. |
| `cat` hangs | Your handler hasn't answered; look at the handler, or `pidin -p <cat pid>`. |
| `cat: /dev/slow: No such file or directory` in step 4 | The server died before `cat` opened it; use a longer sleep. |
| First `ssh` asks *Are you sure you want to continue connecting* | Answer `yes` (the VM's new host key). |
| `hostfwd ... Address already in use` (port 2222) | An old QEMU is still running; quit it with Ctrl-A X. |
| `qemu-system-x86_64: command not found` on a Mac | `brew install qemu` |
| Builds are very slow on Apple Silicon | The SDP container runs under amd64 emulation; expect 2–3× the stated times. |

### Exercises

1. Make `/dev/sensor` return JSON, and have the C thermostat parse a field.
2. Give the mock heater a `DCMD_HEATER_GET` (`__DIOF`) that returns the relay state, and test it
   with `qnxpy.devctl(fd, dcmd, size=4)`.
3. Use `reply_stream()` for an endless `/dev/random-walk` that `head -c 100` can read.
   *Hint:* `req.reply_stream(("%.2f\n" % v).encode())` on every read, ignoring `req.offset`.
4. Use `events=True` to log which pids open your device.
5. Run two servers: a Python `Channel` that a C program pulses once a second, and the
   sensor that serves the last value received.

### Where to go next

- **Limits:** Python adds tens of microseconds per message and isn't hard real-time. Use it
  for test fixtures, prototypes, tooling and slow control paths, and keep 1 kHz control
  loops in C.
- **Reference:** the API section of the [README](../README.md), and QNX's
  [resource manager guide](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.resmgr/topic/about.html).
