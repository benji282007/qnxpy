# qnxpy

**Write a QNX device in 20 lines of Python, and existing C programs can't tell the difference.**

qnxpy brings QNX Neutrino's native IPC to Python: **message passing**
(`MsgSend`/`MsgReceive`/`MsgReply`), **pulses**, **`name_attach`/`name_open`**, and
**resource managers**. A Python script can own a path such as `/dev/sensor`.
Then `cat`, `echo`, `open()` and any existing C client talk to it like a real driver.

It ships in two forms that share one C core:

| | for | size | `/dev/sensor` online after launch |
|---|---|---|---|
| **`qnxpy`**: CPython extension | the CPython 3.13 that ships with QNX SDP 8.0 | 52 KiB `.so` | 110 ms |
| **`qnx`**: MicroPython module + **first MicroPython port for QNX** | small targets, fast start, fixed heap | 518 KiB total interpreter | **25 ms** |

```python
# examples/sensor.py: runs unchanged on CPython and MicroPython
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
            req.error(22)                    # EINVAL: "write: Invalid argument"
```

```console
# python3 sensor.py &          (or: micropython sensor.py &)
# ls -l /dev/sensor
crw-rw-rw-  1 root root 0,   1 2026-12-15 03:21 /dev/sensor
# cat /dev/sensor
21.50
# echo 30 > /dev/sensor; cat /dev/sensor
25.75
# echo bogus > /dev/sensor; echo $?
1                                              <- write() failed with EINVAL
# kill -9 %1; ls /dev/sensor
ls: /dev/sensor: No such file or directory     <- the kernel cleaned up the path
```

## Why

QNX systems are built from processes that talk by message passing, and devices
are resource managers. Writing a resource manager in C means `resmgr_attach`,
`iofunc_*` defaults, a dispatch loop, offset bookkeeping and IOV replies. The exact same sensor in C is
**88 lines** ([examples/sensor_c.c](examples/sensor_c.c)); in Python it's **16**, and it
behaves the same. So you can:

- **Mock hardware for hardware-in-the-loop tests and CI.** A fake `/dev/can0`,
  `/dev/imu` or `/dev/gpio` in Python. The production C code under test opens and reads it
  unchanged.
- **Prototype a driver's interface** before writing it in C, then swap in the
  C version behind the same path.
- **Glue and tooling**: talk to any `name_attach()` service from a Python script,
  for example to inspect, poke or load-test it.
- **Teach QNX's IPC model** interactively at a Python prompt.

## Architecture

```mermaid
flowchart LR
  subgraph clients["Unmodified clients"]
    cat["cat / echo / ls"]
    cprog["C program<br/>open() read() write()"]
    cmsg["C program<br/>name_open() + MsgSend()"]
  end
  subgraph proc["QNX microkernel (procnto)"]
    pm["path manager<br/>/dev/sensor → chid"]
    k["MsgSend / MsgReceive / MsgReply / pulses"]
  end
  subgraph py["Python process"]
    core["qnxpy_core.c<br/>resmgr + iofunc defaults<br/>deferred replies"]
    cpy["qnxpy (CPython 3.13 ext)"]
    mpy["qnx (MicroPython module)"]
    user["your 20-line script"]
  end
  cat & cprog --> pm --> k
  cmsg --> k
  k <--> core
  core --- cpy & mpy
  cpy & mpy --- user
```

**The key design decision is deferred replies.** The C `io_read`/`io_write` handlers never call
into the interpreter. They validate the request with `iofunc_read_verify` or `iofunc_write_verify`,
record `(rcvid, ocb, nbytes, offset, payload)`, and return `_RESMGR_NOREPLY`.
The client stays **REPLY-blocked** while the Python code decides, then answers
with `MsgReply`/`MsgError`. This has three consequences:

- There's no Python inside a resmgr callback frame, and the GIL is released while waiting. Other
  Python threads keep running.
- `open`, `close`, `stat`, `lseek` and permissions are handled by the standard `iofunc` layer in C.
- If Python never answers a request, the client still gets unblocked. Asking for the next request
  fails the previous one with `EIO`, and so does garbage-collecting a `Message`.
  No client is ever stuck forever.

`src/qnxpy_core.c` is plain C with no Python headers. That's why the same core drives both
interpreters, and why a Lua or Rust binding could reuse it.

## Results

All numbers below come from QNX SDP 8.0 x86_64 running in **QEMU with software
CPU emulation (TCG) on an Apple M4**. Absolute latencies are
emulator numbers; compare the rows with each other, not with real hardware.
The raw output is in [docs/results](docs/results).

**MsgSend round trip, 64-byte message, 3000 iterations:**

| path | p50 | p99 |
|---|---|---|
| C client → C server (baseline) | 28 µs | 42 µs |
| C client → **MicroPython** server | 37 µs | 59 µs |
| MicroPython client → C server | 37 µs | 60 µs |
| Python client → C server | 46 µs | 72 µs |
| C client → **CPython** server | 63 µs | 91 µs |

A MicroPython server adds about 9 µs to the C baseline (emulated).

**The same `sensor.py` under each interpreter:**

| | launch → `/dev/sensor` exists | code | data |
|---|---|---|---|
| CPython 3.13 + qnxpy | 110 ms | 6.9 MB | 4.8 MB |
| MicroPython + qnx | **25 ms** | **2.0 MB** | **2.3 MB** |

**Tests, all run on the QNX target:**

- `tests/test_qnxpy.py`, **25/25**:
  - send, receive, reply and error
  - truncation, and large messages (200 KB via `MsgRead`)
  - pulses and timeouts
  - GIL release while blocked, and EIO for unanswered messages
  - an unmodified C client and C pulses into Python
  - resmgr behaviour: `cat`, partial reads and writes, errno propagation, stale-request refusal
  - open/close events, mode and stat, and `kill -9` cleanup
- `tests/test_micropython.py`, **6/6**: CPython, C and MicroPython talking to each other in every direction.
- **MicroPython's own upstream test-suite on QNX: 937/938 test files**
  (28,397 test cases; 126 skipped for optional features that aren't built). The one failure is
  covered under [Limitations](#limitations).

## The MicroPython port

To our knowledge this is the first MicroPython build for QNX. It's a small, upstreamable patch set
([micropython/patches](micropython/patches)) against `micropython/micropython`
(commit in [UPSTREAM_COMMIT](micropython/UPSTREAM_COMMIT)):

1. `sys.platform == "qnx"`. QNX's `struct dirent` has no `d_type`, so the patch doesn't assume it.
2. A `qnx` variant of the unix port:
   - QNX's `POLL*` bit values differ from Linux's, so the POSIX poll fast-path is off.
   - Features that need libraries QNX doesn't ship are disabled: ffi, ssl, btree, fat/lfs.
   - pthreads live in libc, and `-lsocket` is added.
3. **A real portability bug fix.** MicroPython's unix `_thread` locks used `pthread_mutex`, relying on
   Linux tolerating unlock from a non-owner thread. QNX mutexes are owner-checked: they fail with
   `EDEADLK`/`EPERM`, which broke `thread_lock5.py` and `thread_heap_lock.py`. On QNX, locks now
   use semaphores, which have no owner, just like Python locks. The Linux thread tests still pass
   (27/27).

There's also a qnx-ports build-files recipe in [ports/micropython](ports/micropython). It builds
both architectures with QNX's standard recursive make and stages the upstream tests for the target.

## Quick start

You need QNX SDP 8.0 (the free non-commercial licence works) and a Linux x86_64 host
or container.

```bash
source ~/qnx800/qnxsdp-env.sh
./build.sh                # qnxpy.so + C tools for x86_64 and aarch64le  -> build/<arch>/
./build-micropython.sh    # clones + patches MicroPython, builds both arches -> build/<arch>/micropython
```

Make a QEMU target with Python included, then boot it:

```bash
mkqnximage --type=qemu --arch=x86_64 --python=yes --data-size=600 --data-inodes=60000 --build
# or use ./run-qemu.sh (Apple Silicon / generic QEMU launcher, ssh on localhost:2222)
```

Copy the files over and run the tests on the target:

```bash
scp build/x86_64/* examples/*.py tests/*.py tools/bench.py root@<target>:/tmp/qnxpy/
ssh root@<target> 'cd /tmp/qnxpy && PYTHONPATH=. python3 -m unittest -v test_qnxpy test_micropython'
ssh root@<target> 'cd /tmp/qnxpy && PYTHONPATH=. python3 bench.py'
```

Installing it for real is just a copy: `qnxpy.so` → `/system/lib/python3.13/lib-dynload/`, and `micropython` → `/usr/bin`.

A step-by-step tutorial is in **[docs/codelab.md](docs/codelab.md): "Your first QNX resource
manager in 20 lines of Python"**.

**Developed and tested with:**
- QNX SDP 8.0.0, using `qcc`/`ntox86_64-gcc`/`ntoaarch64-gcc` 12.2
- CPython 3.13.7 (the one in the SDP), and MicroPython 1.30.0-preview
- Targets: x86_64 under QEMU 11.1, run on the target. aarch64le cross-builds, but hasn't been run here.

## API

Both modules have the same API; only the import name differs.

```python
# --- servers ---
ch = qnxpy.Channel()                 # ChannelCreate()
ch = qnxpy.Channel("my-service")     # name_attach(): C clients find it with name_open()
m = ch.receive(timeout=None)         # -> Message | Pulse | None (timeout). GIL released.
for m in ch: ...                     # receive forever
m.data, m.pid, m.type                # bytes, sender pid, first 16 bits
m.reply(b"...", status=None)         # MsgReply; client's MsgSend() returns status (default len)
m.error(errno.EBUSY)                 # MsgError; client's MsgSend() fails with that errno
p.code, p.value                      # Pulse

# --- clients ---
c = qnxpy.open("my-service")         # name_open()
c = qnxpy.connect(pid, chid)         # ConnectAttach()
reply = c.send(b"...", reply_size=4096, timeout=None)   # MsgSend
c.pulse(code, value)                 # MsgSendPulse, code 0..127

# --- resource managers ---
rm = qnxpy.ResMgr("/dev/x", mode=0o666, events=False)
for req in rm:                       # or rm.wait(timeout)
    req.kind                         # "read" | "write" | ("open" | "close" with events=True)
    req.reply(content)               # read: whole file content; sliced at the fd's offset
    req.reply_stream(chunk)          # read: raw bytes, no slicing (endless streams)
    req.reply(n=None)                # write: bytes accepted (default all)
    req.error(errno.EIO)
    req.data, req.text, req.nbytes, req.offset, req.pid
rm.open_count; rm.close()

qnxpy.set_priority(prio, policy=qnxpy.SCHED_RR); qnxpy.get_priority()   # CPython only
```

Every blocking call releases the GIL, honours `timeout=` through the kernel's `TimerTimeout()`, and turns
signals into Python exceptions (Ctrl-C works).

## Limitations

- **This is a control and test plane, not a 1 kHz safety path.** Python adds tens of µs per
  message and isn't deterministic: CPython has GC and the GIL, and MicroPython has GC pauses.
  Use it to mock, prototype, test and glue, and keep hard-real-time loops in C.
- **One request at a time per `ResMgr`.** `wait()` must be called from one thread only. If you
  need concurrency, answer quickly or use several resource managers.
- **Only `read` and `write` reach Python.** `devctl`, `select`/`poll` notification, directories,
  `mmap` and `xtype` reads aren't supported yet; they get `ENOSYS` or the iofunc default.
- **`ResMgr` needs root.** Registering a path needs `PROCMGR_AID_PATHSPACE`. The message-passing
  APIs don't.
- **Watch out for self-calls.** A process may `open()` its own path (we pass `_RESMGR_FLAG_SELF`), but only
  while another thread is running the `ResMgr` loop; otherwise it deadlocks.
- **MicroPython blocks the VM.** Blocking calls stop the whole VM (MicroPython threads aren't
  GIL-based here). Signals still interrupt them.
- **Not yet run on aarch64.** aarch64le binaries are built but not run on hardware or `qemu-virt`.
- **One known MicroPython test failure.** `extmod/select_poll_basic.py` expects `POLLNVAL` on a closed fd from the
  generic poll path. This needs the POSIX poll fast-path, which needs remapping QNX's poll bits.

## Repository layout

```
src/qnxpy_core.[ch]    interpreter-independent resmgr core (deferred replies)
src/qnxpy_cpython.c    CPython 3.13 extension: module `qnxpy`
micropython/qnx/       MicroPython user C module: module `qnx`
micropython/patches/   QNX patches for upstream MicroPython
ports/micropython/     qnx-ports build-files recipe
examples/              sensor.py, echo_server.py (both interpreters), sensor_c.c (same sensor in C),
                       qnxmsg.c (plain C client)
tools/                 qnxbench.c (C server/client), bench.py
tests/                 on-target tests (unittest; pytest isn't on the image)
docs/                  codelab, recorded results
```

## License

Apache-2.0. The MicroPython patches are offered under MicroPython's MIT licence.
