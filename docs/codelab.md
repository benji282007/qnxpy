# Codelab: Your first QNX resource manager in 20 lines of Python

**Time:** about 30 minutes. **Level:** you know some Python; no QNX experience needed.

On QNX, almost everything is a server that another process talks to with
**messages**. A *resource manager* is a server that owns a **path** like
`/dev/ser1`. When a program calls `open()`, `read()` or `write()` on that path,
the C library turns the call into messages sent to the server. In this codelab you'll
write one of those servers in Python, and existing C programs will use it without
knowing.

You will:

1. Boot a QNX 8.0 target that has Python.
2. Create `/dev/hello` in **five lines**, and see the message passing underneath.
3. Build a read/write temperature sensor with proper error codes.
4. Talk to plain C programs with `MsgSend` and pulses.
5. See how QNX cleans up when your server crashes.
6. Run the same code on MicroPython.
7. Use your fake device to test a real C program: hardware-in-the-loop with no hardware.

---

## 0. Set up a target

You need [QNX SDP 8.0](https://www.qnx.com/products/everywhere/) (free for
non-commercial use) on a Linux x86_64 host or container, plus QEMU.

```bash
source ~/qnx800/qnxsdp-env.sh
git clone https://github.com/benji282007/qnxpy && cd qnxpy
./build.sh && ./build-micropython.sh        # -> build/x86_64/

mkdir -p ~/vm && cd ~/vm
mkqnximage --type=qemu --arch=x86_64 --python=yes --ssh-ident=$HOME/.ssh/id_ed25519.pub \
           --data-size=600 --data-inodes=60000 --build
QNX_IMG=~/vm/output ~/qnxpy/run-qemu.sh &   # ssh on localhost:2222
```

> **Apple Silicon:** run the SDP tools in an x86_64 Linux container (Docker with
> Rosetta works), and use `run-qemu.sh`. It boots the image with QEMU's TCG
> emulator, so no KVM is needed.

Copy qnxpy over and log in:

```bash
scp -P 2222 build/x86_64/* examples/* root@localhost:/tmp/qnxpy/
ssh -p 2222 root@localhost
cd /tmp/qnxpy && export PYTHONPATH=/tmp/qnxpy
python3 -c "import qnxpy; print(qnxpy.__version__)"     # 0.1.0
```

## 1. Five lines: `/dev/hello`

```python
# hello.py
import qnxpy

for req in qnxpy.ResMgr("/dev/hello"):
    req.reply("hello from Python\n")
```

```console
# python3 hello.py &
# cat /dev/hello
hello from Python
# ls -l /dev/hello
crw-rw-rw-  1 root root 0, 1 ... /dev/hello
```

That's a real QNX resource manager. `cat` is an ordinary C program, and it has
no idea Python is involved.

### What just happened?

1. `ResMgr("/dev/hello")` asked the **process manager** to route the path
   `/dev/hello` to a channel this process owns.
2. `cat` called `open("/dev/hello")`. The C library asked the process manager who owns
   that path, then sent an *open* message to your channel. qnxpy answered it in C
   with QNX's standard `iofunc` layer, which also checks permissions.
3. `cat` called `read()`, which sent a *read* message. qnxpy's C layer
   **didn't reply yet**. It handed you a `Request` and left the client blocked.
4. `req.reply(...)` sent the bytes back with `MsgReply()`, and `cat` woke up.

You can watch step 3 happen. Make the server slow:

```python
# slow.py
import qnxpy, time
for req in qnxpy.ResMgr("/dev/slow"):
    time.sleep(3)
    req.reply("done\n")
```

```console
# python3 slow.py &
# cat /dev/slow &
# pidin -p $! -F "%a %b %N %J %B"
     pid tid name   STATE   Blocked
62337046   1 cat    REPLY   62324757      <- blocked on the Python process
```

`REPLY` means "I sent a message and I'm waiting for an answer". That's QNX's
synchronous message passing. The client uses no CPU while it waits, and the kernel
knows exactly who it's waiting for.

**Why does `cat` print the text only once?** `req.reply(content)` treats `content` as the
*whole file*. qnxpy slices it at the client's file offset, so the second `read()`
gets 0 bytes, which is end-of-file. To send endless data instead, use
`req.reply_stream(chunk)`.

## 2. A sensor that reads and writes

```python
# sensor.py
import qnxpy

temp, target = 21.5, 21.5

for req in qnxpy.ResMgr("/dev/sensor"):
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
```

`req.error(errno)` replies with `MsgError()`. The client's `write()` returns -1
with that `errno`, exactly as if a C driver had refused it. Any C program sees
`EINVAL`, and Python clients get `OSError(22)`.

> **Try it:** add `events=True` to `ResMgr(...)`. You'll then also get `"open"` and `"close"`
> requests (no reply needed), and `rm.open_count` tells you how many file
> descriptors are open.

## 3. Talking to C with messages and pulses

Resource managers use the POSIX file API. Many QNX services skip files and exchange
raw messages instead. A Python server can do that too:

```python
# echo_server.py (shortened)
import qnxpy
with qnxpy.Channel("qnxpy-demo") as ch:      # name_attach("qnxpy-demo")
    for msg in ch:
        if isinstance(msg, qnxpy.Pulse):
            print("pulse", msg.code, msg.value)
            if msg.code == 1:
                break
            continue
        msg.reply(b"python got: " + msg.data.upper())
```

`qnxmsg` is a 40-line C program that uses only `name_open()`, `MsgSend()` and
`MsgSendPulse()`, and knows nothing about Python:

```console
# python3 echo_server.py &
# ./qnxmsg qnxpy-demo "hello from C"
reply (25 bytes): python got: HELLO FROM C
# ./qnxmsg -p qnxpy-demo 7 42          # a pulse: 1 byte of code + 32 bits of value
pulse code=7 value=42
```

A **pulse** is QNX's non-blocking notification. The sender doesn't wait for a reply.
Interrupt handlers and timers deliver events this way.

Python can be the client, too:

```python
c = qnxpy.open("qnxpy-demo")             # name_open
print(c.send(b"hi"))                     # MsgSend, blocks until reply
c.pulse(1)                               # MsgSendPulse
```

## 4. Crash safety: what happens when Python dies?

```console
# python3 sensor.py &
# kill -9 $!
# ls /dev/sensor
ls: /dev/sensor: No such file or directory
```

The kernel owns the path-to-channel mapping, so when the process dies the path
disappears at once. Clients that were blocked on it get an error instead of hanging:

```console
# python3 slow.py &
# cat /dev/slow &          # REPLY-blocked for 3 s...
# kill -9 %1               # ...kill the server meanwhile
cat: /dev/slow: No such process
```

That's a property of QNX, not of qnxpy. You can restart the server under a
supervisor and clients reconnect on their next `open()`.

qnxpy adds one more guarantee: **no client is ever left blocked**.
- If your loop asks for the next request without answering the previous one,
  the previous client gets `EIO`.
- If a received `Message` is garbage-collected without a reply, the sender gets `EIO`.

## 5. Same code, MicroPython

The `micropython` binary you built includes the same API as the module `qnx`.
`examples/sensor.py` tries both imports, so it runs unchanged:

```console
# ./micropython sensor.py &
# cat /dev/sensor
21.50
```

Why bother? On the same target, `sensor.py` is serving `/dev/sensor`
**25 ms** after launch under MicroPython, versus **110 ms** under CPython. It also uses
**4.2 MB** of memory instead of 11.6 MB, and a C client's round trip is 37 µs instead of 63 µs.
For a small board, or a device that must appear early at boot, that difference matters.

## 6. Hardware-in-the-loop testing without hardware

This is the reason qnxpy exists. `thermostat.c` is a "production" C program:

```c
int fd = open(dev, O_RDONLY);           // /dev/sensor in production
read(fd, buf, sizeof buf - 1);
printf("%.1f %s\n", t, t < 19.0 ? "HEAT_ON" : t > 21.0 ? "HEAT_OFF" : "HOLD");
```

To test it, mock the device in Python and drive every case, including a failing sensor:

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
    self.assertEqual(run_thermostat().stdout.strip(), "15.2 HEAT_ON")
```

```console
# python3 -m unittest -v test_thermostat
test_cold_turns_heat_on ... ok
test_comfortable_holds ... ok
test_hot_turns_heat_off ... ok
test_sensor_failure_is_reported ... ok
```

The C binary was not modified, recompiled or linked against anything. It just
opened a path.

## 7. Where to go next

- **Limits:** Python adds tens of microseconds per message and isn't hard real-time.
  Use it for test fixtures, prototypes, tooling and slow control paths. Keep
  1 kHz control loops in C.
- **Exercises:**
  1. Make `/dev/sensor` return JSON, and have the C thermostat parse a field.
  2. Use `reply_stream()` for an endless `/dev/random-walk` that `head -c 100` can read.
  3. Use `events=True` to log which pids open your device.
  4. Run two servers: a Python `Channel` that a C program pulses once a second,
     and the sensor that serves the last value received.
- **Reference:** the API section of the [README](../README.md), and QNX's
  [resource manager docs](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.resmgr/topic/about.html).
