# qnxpy

**Write a QNX device driver in 18 lines of Python, and existing C programs that `open`, `read`, `write` and `devctl` it can't tell the difference.**

**[Watch the 3-minute demo ▶](https://youtu.be/jrlhvedATOQ)** · **[Try it: the 30-minute codelab →](docs/codelab.md)**

[Codelab](docs/codelab.md) · [Use it in CI](#use-it-in-a-test-rig-or-ci) · [AI assistants (MCP)](mcp) · [Results](docs/results) · [MicroPython port](ports/micropython) · [API](#api) · [Limitations](#limitations)

![An 18-line Python script serves /dev/sensor; cat reads it like a C driver](docs/img/demo.gif)

![A qnxpy session on QNX 8.0: cat reads a Python device, errors propagate, cat is REPLY-blocked on Python, hardware-in-the-loop tests pass, kill -9 removes the path](docs/img/session.svg)

qnxpy brings QNX Neutrino's native IPC to Python: **message passing**
(`MsgSend`/`MsgReceive`/`MsgReply`), **pulses**, **`name_attach`/`name_open`**, and
**resource managers**. A Python script can own a path such as `/dev/sensor`.
Then `cat`, `echo`, `open()` and any existing C client talk to it like a real driver.

It ships in two forms that share one C core:

| | for | size | `/dev/sensor` online after launch |
|---|---|---|---|
| **`qnxpy`**: CPython extension | the CPython 3.13 that ships with QNX SDP 8.0 | 52 KiB `.so` | 110 ms |
| **`qnx`**: MicroPython module + a **MicroPython port for QNX**¹ | small targets, fast start, fixed heap | 522 KiB total interpreter | **25 ms** |

<sub>Measured under QEMU with software CPU emulation (TCG). Most of the 110 ms is CPython's own startup (109 ms for
`python3 -c pass`); qnxpy's import costs single-digit ms. ¹ New: see [MicroPython port](#the-micropython-port).</sub>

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
            if not -50 <= float(req.text) <= 150:    # also rejects nan and inf
                raise ValueError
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
# slay -s KILL -f python3; ls /dev/sensor
ls: /dev/sensor: No such file or directory     <- the kernel cleaned up the path
```

### For reviewers: verify the QNX connection in five minutes

| what | where |
|---|---|
| **Built for** | QNX SDP 8.0, `qcc` (gcc_ntox86_64 / gcc_ntoaarch64le); targets: QEMU x86_64 image from `mkqnximage`, and the Raspberry Pi 4 BSP on QEMU `raspi4b` ([Quick start](#quick-start)) |
| **QNX APIs, with file:line** | `resmgr_attach`, `iofunc_*`, `_RESMGR_NOREPLY`, `MsgReceive`/`MsgReply`/`MsgError`, `MsgRead`, unblock and disconnect pulses, `name_attach`, `TimerTimeout`: [src/qnxpy_core.c](src/qnxpy_core.c), [src/qnxpy_cpython.c](src/qnxpy_cpython.c), [micropython/qnx/modqnx.c](micropython/qnx/modqnx.c), mapped in [QNX primitives used](#architecture) |
| **Runs on QNX 8.0: logs** | 72/72 on-target tests ([JUnit XML](docs/results/junit-x86_64.xml), [log](docs/results/tests-x86_64.txt)), MicroPython's upstream suite 938/938 ([log](docs/results/micropython-upstream-suite-x86_64.txt)), aarch64 smoke test ([log](docs/results/smoke-aarch64le-rpi4-qemu.txt)), a live AI session ([transcript](docs/results/mcp-session-x86_64.txt)) |
| **Build recipes** | [build.sh](build.sh), [build-micropython.sh](build-micropython.sh), the qnx-ports recipe [ports/micropython](ports/micropython) (nto-x86_64-o, nto-aarch64-le) |
| **Upstream contributions** | [micropython#20127](https://github.com/micropython/micropython/pull/20127) (QNX support in `ports/unix`), [qnx-ports/build-files#388](https://github.com/qnx-ports/build-files/pull/388) (the recipe) |
| **Codelab** | [docs/codelab.md](docs/codelab.md): from an empty machine to a Python driver, HIL tests and an AI session in about an hour |

## Why

QNX systems are built from processes that talk by message passing, and devices
are resource managers. Writing a resource manager in C means `resmgr_attach`,
`iofunc_*` defaults, a dispatch loop, offset bookkeeping and IOV replies. The exact same sensor in C is
**89 lines of code** ([examples/sensor_c.c](examples/sensor_c.c)); in Python it's **18**, and it
behaves the same (counted by [tools/loc.py](tools/loc.py): no blanks or comments). So you can:

- **Mock hardware for hardware-in-the-loop tests and CI.** A fake `/dev/can0`,
  `/dev/imu` or `/dev/gpio` in Python, including its `devctl()` commands. The production C code
  under test opens, reads, writes and controls it unchanged:

  ```python
  from qnxmock import MockDevice                    # full version: examples/test_thermostat.py
  with MockDevice("/dev/mock-heater") as heater:
      heater.devctl[DCMD_HEATER_SET] = None         # accept the command
      subprocess.run(["./thermostat", "/dev/mock-sensor", "/dev/mock-heater"])
      assert heater.devctls == [(DCMD_HEATER_SET, b"\x01\0\0\0")]
  ```
- **Prototype a driver's interface** before writing it in C, then swap in the
  C version behind the same path.
- **Glue and tooling**: talk to any `name_attach()` service from a Python script,
  for example to inspect, poke or load-test it.
- **Teach QNX's IPC model** interactively at a Python prompt.

## Architecture

![How a read() reaches Python: the C core parks the request (_RESMGR_NOREPLY), the client stays REPLY-blocked, Python replies](docs/img/deferred-reply.png)

```mermaid
flowchart LR
  subgraph clients["Unmodified clients"]
    cat["cat / echo / ls"]
    cprog["C program<br/>open() read() write()"]
    cmsg["C program<br/>name_open() + MsgSend()"]
  end
  subgraph proc["QNX microkernel (procnto)"]
    pm["path manager<br/>open() only: /dev/sensor → chid"]
    k["MsgSend / MsgReceive / MsgReply / pulses"]
  end
  subgraph py["Python process"]
    core["qnxpy_core.c<br/>resmgr + iofunc defaults<br/>deferred replies"]
    cpy["qnxpy (CPython 3.13 ext)"]
    mpy["qnx (MicroPython module)"]
    user["your 18-line script"]
  end
  cat & cprog -->|open| pm --> k
  cat & cprog -.->|read, write, devctl| k
  cmsg --> k
  k <--> core
  core --- cpy & mpy
  cpy & mpy --- user
```

**The key design decision is deferred replies.** The C `io_read`/`io_write` handlers never call
into the interpreter. They validate the request with `iofunc_read_verify` or `iofunc_write_verify`,
record `(rcvid, ocb, nbytes, offset, payload)`, and return `_RESMGR_NOREPLY`.
The client stays **REPLY-blocked** (the kernel state of a client waiting in `MsgSend` for an
answer) while the Python code decides, then answers
with `MsgReply`/`MsgError`. This has three consequences:

- There's no Python inside a resmgr callback frame, and the GIL is released while waiting. Other
  Python threads keep running.
- `open`, `close`, `stat`, `lseek` and permissions are handled by the standard `iofunc` layer in C.
- Forgotten answers don't strand clients. Asking for the next request fails the previous one with
  `EIO`, and so does garbage-collecting an unanswered `Message`. If a client times out or gets a
  signal while a CPython `Channel` holds its message, the kernel's unblock pulse releases it with
  `EINTR` the next time the server is in `receive()`, and a late `reply()` returns `False`
  (see [Limitations](#limitations) for the case of a handler that is still running).

**QNX primitives used, and where:**

| QNX mechanism | what qnxpy does with it | where |
|---|---|---|
| `resmgr_attach` + `iofunc_*` defaults, `_RESMGR_FLAG_SELF` | a Python script owns a path; `open`/`stat`/permissions stay in C | `src/qnxpy_core.c:209` |
| `iofunc_read_verify` / `_write_verify`, `_RESMGR_NOREPLY` | deferred replies: the client stays REPLY-blocked while Python decides | `src/qnxpy_core.c:87`, `:95` |
| `resmgr_msgget`, `MsgReply`/`MsgReplyv`/`MsgError` | write payloads in, data (IOVs) or an `errno` out | `src/qnxpy_core.c:112`, `:304`, `:339`, `:346` |
| `iofunc_devctl_default`, `__DIOT`/`__DIOF` | `devctl()` commands reach Python, decoded | `src/qnxpy_core.c:126` |
| `_PULSE_CODE_UNBLOCK`, `_PULSE_CODE_DISCONNECT`, iofunc `unblock` | timed-out or vanished clients are released, late replies return `False` | `src/qnxpy_cpython.c:326`, `:338`; `src/qnxpy_core.c:171` |
| `TimerTimeout` + `SIGEV_UNBLOCK_INIT`, `dispatch_timeout` | timeouts on `send`/`receive`; `ResMgr.wait` uses the dispatch layer's timeout | `src/qnxpy_core.c:165`, `:250` |
| `name_attach` / `name_open`, `ConnectAttach`, `_IO_CONNECT` | named channels (with the `name_open` handshake) and raw pid/chid connections | `src/qnxpy_cpython.c:237`, `:546`, `:535`, `:354` |
| `MsgRead`, `MsgSendPulse` | messages over 4 KiB (tested at 200 KB), pulses both ways | `src/qnxpy_cpython.c:367`, `:488` |
| QNX mutex/signal semantics in MicroPython | semaphore locks; GC scans threads parked in blocking calls | `ports/micropython/patches/0002`, `0003` |
| `mkqnximage`, QNX RPi4 BSP, qnx-ports recipe | x86_64 image, aarch64 Raspberry Pi 4 image, upstream packaging | `tools/rpi4/`, `ports/micropython/` |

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
| CPython client → C server | 46 µs | 72 µs |
| C client → **CPython** server | 63 µs | 91 µs |

A MicroPython server adds about 9 µs to the C baseline, CPython about 35 µs (emulated).
(`bench.py` also prints a same-process Python→Python row, 26 µs; it's lower than C→C only because
client and server share one process, so it isn't comparable.)

**The same `sensor.py` under each interpreter:**

| | launch → `/dev/sensor` exists | code | data | total |
|---|---|---|---|---|
| CPython 3.13 + qnxpy | 110 ms | 6.9 MB | 4.8 MB | 11.6 MB |
| MicroPython + qnx | **25 ms** | **2.0 MB** | **2.3 MB** | **4.3 MB** |

**Tests, all run on the QNX target:**

All 72 pass ([output](docs/results/tests-x86_64.txt)); the codelab was also run verbatim
([transcript](docs/results/codelab-walkthrough-x86_64.txt)).

- `tests/test_qnxpy.py`, **35**:
  - send, receive, reply and error
  - truncation, and large messages (200 KB via `MsgRead`)
  - pulses and timeouts
  - GIL release while blocked, and EIO for unanswered messages
  - an unmodified C client and C pulses into Python
  - resmgr behaviour: `cat`, partial reads and writes, errno propagation, stale-request refusal
  - open/close events, mode and stat, and `kill -9` cleanup
  - client timeout against a held message, replies to vanished senders, raw `send`, zero-byte write ack
  - `devctl` in both directions (and off by default), `wait(timeout)`
  - both sensor examples refuse `nan`, `inf`, garbage and implausible values
- `tests/test_micropython.py`, **10**: CPython, C and MicroPython talking to each other in every
  direction, `devctl` into MicroPython, and GC while a client thread is blocked (below).
- `examples/test_thermostat.py`, **7**: an unmodified C program tested against a mocked sensor
  and a mocked `devctl`-controlled heater, including failures of each, plus regression tests for
  the fail-unsafe bug in `thermostat_v1` (below).
- `examples/test_speedmon.py`, **7**: a CAN-style C monitor against a mocked `/dev/can` frame
  source: normal traffic, a late frame (timing fault → timeout diagnostic trouble code, DTC), implausible values,
  bus-off before and during operation, and a refused bitrate `devctl`.
- `tests/test_mcp.py`, **13**: the MCP server driven over stdio like a real client.
- **MicroPython's own upstream test-suite on QNX: 938/938 test files pass**
  (28,397 test cases; 126 skipped for optional features that aren't built). The last failure,
  `select_poll_basic`, was a real bug: a closed socket polled as "no events" instead of
  `POLLNVAL` on ports without the POSIX poll fast path. Fixed in patch `0004`.

## Use it in a test rig or CI

The production C source stays unmodified (rebuilt for the test target); Python sits behind
`/dev/*` and injects the faults
that are hard to produce on a bench:

| situation | fault to inject | in qnxpy | example |
|---|---|---|---|
| sensor dropout (ADAS, body) | `EIO`, garbage, `nan` | `mock.fail = errno.EIO`, `mock.read = "ERR"` | `examples/test_thermostat.py` |
| actuator refuses a command | `ENOTTY`/`EPERM` on `devctl` | leave the command code (`dcmd`) out of `mock.devctl` | `test_heater_failure_is_reported` |
| CAN signal timeout, bus-off | a late frame, `EIO` mid-stream | `mock.delay = 0.3`, `stream=True` frames | `examples/test_speedmon.py` |
| implausible signal | out-of-range or jumping values | `mock.read = lambda req: next_frame()` | `test_implausible_jump_is_a_dtc` |
| hung server | a client stuck in REPLY | `qnx_blocked_on` explains who waits for whom | `mcp/README.md` |

`examples/speedmon.c` is a small CAN-style vehicle-speed monitor (SocketCAN frame layout, a
bitrate `devctl`, a 100 ms signal timeout, plausibility checks). Each of its 7 tests is a few
lines of Python and the whole file runs in under 2 s on the emulated target, with no CAN hardware:
It shows the pattern, not a drop-in CAN double: real QNX CAN stacks (io-sock CAN sockets,
the `dev-can-*` drivers' own `devctl`s) aren't mocked yet.

```python
def test_late_frame_is_a_timeout_dtc(self):
    self.bus([speed(50)] * 5, delays=[0, 0, 0.3])          # third frame 300 ms late
    out = self.run_monitor(7)                               # exit 7: timeout DTC
    self.assertIn("SAFE_STATE", out)
```

**In CI:** build once with the SDP, make a QEMU image with `mkqnximage` (codelab step 0), then
on every run: boot it headless (`tools/run-qemu.sh`, ~10–60 s under TCG; KVM is used when available but untested here),
copy the binaries (`tools/vm.sh push`) and run `python3 tools/junit.py test_speedmon ...`: it
writes JUnit XML (standard library only) and its exit status gates the job. The full 72-test
suite takes about 35 s on the emulated target. A GitLab job template is in
[docs/ci/qnx-hil.gitlab-ci.yml](docs/ci/qnx-hil.gitlab-ci.yml); it needs a runner with the SDP.

**Which timeouts can be tested.** `mock.delay` keeps the client REPLY-blocked, exactly like a
slow driver. A client that measures its own deadline sees the fault: `speedmon.c` compares
timestamps after each `read()`, so it reports the timeout when the late frame arrives, and a
watchdog thread would see it at the deadline. A client that relies on a **kernel timeout on the
blocking call itself** (`TimerTimeout()` around `read()`) never sees its timeout: the mock is
sleeping, not receiving, so when it replies `read()` simply succeeds. We checked this on the
target: a 100 ms `TimerTimeout` against `mock.delay = 0.3` returned the data after 309 ms.
Test that style with `mock.fail = errno.ETIMEDOUT` instead.

**Tool qualification (ISO 26262-8 §11).** A mock that answered wrongly could hide a defect.
- **What's needed:** if mock results are used as verification evidence, the project's safety
  team has to assess qnxpy as a tool (tool impact and error detection, giving its tool
  confidence level).
- **What qnxpy provides as input:** detection. Every mock keeps an evidence log of each request
  it served (`mock.log`: kind, time, client pid, injected delay, errno or byte count;
  `mock.save_log("x.json")` for the test report; `qnx_mock_log` over MCP), `test_speedmon`
  asserts on that log to prove the fault was really injected, and the on-target suite here could
  form the basis of a tool validation suite once traced to the project's tool use cases. Python belongs in a **test image variant** only, never
  the production image.
- **What's missing:** a qualification kit (safety manual, validation report). That's the next
  step for production use.

## AI assistants on a live QNX target (MCP)

[`mcp/qnx_mcp.py`](mcp) is a Model Context Protocol server built on qnxpy. It runs **on the
target** and is reached over `ssh`, so Claude, Cursor or any MCP client can list devices, read
them, send `devctl`s and messages, see who is REPLY-blocked on whom, **mock hardware**, and run
the program under test. It is read-only unless started with `--allow-write` / `--allow-exec`.
It needs no API keys and no dependencies.

Example: the thermostat as first committed (commit a751c5c, before qnx_mcp existed) had a
fail-unsafe bug. A sensor answering `ERR` was read as 0.0 °C, so the heater turned **on** and
the program reported success. A scripted MCP session ([transcript](docs/results/mcp-session-x86_64.txt),
[calls](mcp/sessions/thermostat.calls)) reproduces it through the tools: mock both devices,
decode the heater's `devctl`, inject faults, then verify the fix. The fixed `thermostat.c`
fails safe (heater off, exit 5); the old one is kept as `thermostat_v1`, and both have
regression tests.

```
>>> qnx_mock_set {"path": "/dev/sensor", "fail_errno": null, "read": "ERR\n"}
>>> qnx_run {"argv": ["/tmp/qnxpy/thermostat_v1", "/dev/sensor", "/dev/heater"]}
<<< {"exit_code": 0, "stdout": "0.0 HEAT_ON\n", "stderr": ""}
>>> qnx_mock_log {"path": "/dev/heater", "clear": true}
<<< {"devctls": [{"dcmd": "0x80040542", "direction": "to device", "size": 4, "class": 5, "cmd": 66, "data_hex": "01000000"}], ...}
```

**Live and unscripted.** We also gave an AI assistant one open task, *"Something on this QNX
target serves /dev/sensor. Find out what it is, how it behaves, and whether any input puts it
in a bad state"*, and let it drive the server call by call
([unedited log](docs/results/mcp-live-x86_64.txt)). In 24 tool calls it identified `sensor_c` from
its RECEIVE state, then found two real bugs in our own C example: a single `nan` write poisoned
the device **permanently** (every later read `nan`, valid writes could not recover it), and
trailing garbage such as `30abc` was accepted. It also tripped over a server weakness: a
misspelt argument (`text` for `data`) was silently ignored and an empty write sent. All three
are fixed, with regression tests: both sensor examples now parse strictly, and `qnx_mcp`
rejects unknown or missing arguments.

## The MicroPython port

We found no earlier public MicroPython port for QNX. It's four small patches ([ports/micropython/patches](ports/micropython/patches)) against
[micropython/micropython](https://github.com/micropython/micropython)
(commit in [UPSTREAM_COMMIT](ports/micropython/UPSTREAM_COMMIT)). **`0001`, `0002` and `0004` are
submitted upstream as [micropython#20127](https://github.com/micropython/micropython/pull/20127)**;
`0003` follows once it has an in-tree caller and a `tests/thread` case.

1. **`0001`, platform support:** `sys.platform == "qnx"`; QNX's `struct dirent` has no `d_type`,
   so the patch doesn't assume it. It also adds a `qnx` variant of the unix port:
   - QNX's `POLL*` bit values differ from Linux's, so the POSIX poll fast-path is off.
   - Features that need libraries QNX doesn't ship are disabled: ffi, ssl, btree, fat/lfs.
   - pthreads live in libc, and `-lsocket` is added.
   - Ctrl-C is delivered synchronously (`MICROPY_ASYNC_KBD_INTR=0`): blocking kernel calls return
     `EINTR` and the exception is raised there, never by longjmp out of a signal handler.
2. **`0002`, a real portability bug fix.** MicroPython's unix `_thread` locks used `pthread_mutex`, relying on
   Linux tolerating unlock from a non-owner thread. QNX mutexes are owner-checked: they fail with
   `EDEADLK`/`EPERM`, which broke `thread_lock5.py` and `thread_heap_lock.py`. On QNX, locks now
   use semaphores, which have no owner, just like Python locks. The Linux thread tests still pass
   (27/27 with `0001`–`0003`, [output](docs/results/micropython-linux-thread-tests.txt); CI re-runs
   the thread and basics tests on Linux with all four patches on every push).
3. **`0003`, a GC deadlock fix for threads in blocking calls.** The unix port's GC scans other threads by
   signalling them. A thread REPLY-blocked in `MsgSend` can't take that signal until its server
   replies (when the server's channel has `_NTO_CHF_UNBLOCK`, as every resmgr and qnxpy channel does), so a same-process server that collects garbage waits forever. New
   `mp_thread_unix_blocking_enter()/exit()` record a thread's registers and stack before a
   blocking call, so the GC scans it without a signal. That also stops GC turning blocking
   calls into `EINTR` on Linux. Without the patch: 20/20 runs deadlock; with it: 0/20
   ([output](docs/results/micropython-gc-parking-x86_64.txt)).
4. **`0004`, `POLLNVAL` for a closed socket.** With the poll fast path off, `select.poll` asks the
   socket itself, and a closed socket (fd -1) reported no events instead of `POLLNVAL`. This
   affects any port that disables the fast path; it was the last failing upstream test on QNX.

[ports/micropython](ports/micropython) is a recipe in the layout of QNX's
[qnx-ports/build-files](https://github.com/qnx-ports/build-files). It applies the patches,
builds both architectures with QNX's recursive make, and stages the upstream tests for the target.
The recipe is submitted to qnx-ports as
[build-files#388](https://github.com/qnx-ports/build-files/pull/388).
Building the `qnx` module in is opt-in (`MICROPY_USER_C_MODULES=`), so the recipe also produces a
plain MicroPython.

## Quick start

You need QNX SDP 8.0 (the free non-commercial licence works) and a Linux x86_64 host
or container. **[Codelab step 0](docs/codelab.md#0-set-up-a-target-one-time-3060-min)** has the
full setup, including Apple Silicon.

```bash
source ~/qnx800/qnxsdp-env.sh
./build.sh                # qnxpy.so + C tools for x86_64 and aarch64le  -> build/<arch>/
./build-micropython.sh    # clones + patches MicroPython, builds both arches -> build/<arch>/micropython
```

Make a QEMU target with Python included, then boot it:

```bash
mkdir -p ~/vm && cd ~/vm
mkqnximage --type=qemu --arch=x86_64 --python=yes --ssh-ident=$HOME/.ssh/id_ed25519.pub \
           --data-size=600 --data-inodes=60000 --build
QNX_IMG=~/vm/output ~/qnxpy/tools/run-qemu.sh   # stays in the foreground; ssh on localhost:2222
```

In a second terminal, copy the files over and run the tests on the target:

```bash
ssh -p 2222 root@localhost mkdir -p /tmp/qnxpy
scp -P 2222 build/x86_64/* examples/* tests/*.py mcp/*.py mcp/sessions/* tools/bench.py tools/loc.py demo.sh root@localhost:/tmp/qnxpy/
ssh -p 2222 root@localhost 'cd /tmp/qnxpy && PYTHONPATH=. python3 -m unittest -v test_qnxpy test_micropython test_thermostat test_speedmon test_mcp'
ssh -p 2222 root@localhost 'cd /tmp/qnxpy && PYTHONPATH=. python3 bench.py'
```

Installing it for real is just a copy: `qnxpy.so` → `/system/lib/python3.13/lib-dynload/`, and `micropython` → `/usr/local/bin` (the recipe's `make install` does this).

A step-by-step tutorial is in **[docs/codelab.md](docs/codelab.md): "Your first QNX resource
manager in 18 lines of Python"**.

**Developed and tested with:**
- QNX SDP 8.0.0, using `qcc`/`ntox86_64-gcc`/`ntoaarch64-gcc` 12.2
- CPython 3.13.7 (the one in the SDP), and MicroPython 1.30.0-preview
- Targets: x86_64 under QEMU 11.1 (all 72 tests). aarch64le: QNX's Raspberry Pi 4 BSP booted in
  QEMU's `raspi4b` machine (4x Cortex-A72), 15 smoke checks pass
  ([log](docs/results/smoke-aarch64le-rpi4-qemu.txt), [how](#aarch64-raspberry-pi-4-image)).

### aarch64 (Raspberry Pi 4 image)

QNX has no QEMU `virt` BSP for the free licence, so the aarch64 check uses QNX's **Raspberry Pi 4
BSP** (Software Center: `com.qnx.qnx800.bsp.hw.raspberrypi_bcm2711_rpi4`) in QEMU's `raspi4b`
machine, or on a real Pi 4. After `./build.sh` and `./build-micropython.sh`:

```bash
tools/rpi4/make-image.sh ~/qnx800/bsp/BSP_raspberrypi-bcm2711-rpi4_*.zip ~/rpi4-img   # in the SDP env
tools/rpi4/boot-qemu.sh ~/rpi4-img                                                     # on the host
```

The image boots straight into [smoke.sh](tools/rpi4/smoke.sh) (15 checks, about a minute) and
then a shell. The script swaps the BSP's startup script for a minimal one with no watchdog, since
QEMU's watchdog resets the board. It also drops the SD, USB, network, I2C and GPIO drivers.
QEMU passes a minimal [device tree](tools/rpi4/rpi4-qemu.dts) in `x0`, because QNX's startup uses
0x100 (where the Pi firmware would put it) as its mailbox buffer.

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
                                     # both return False if the sender is already gone
p.code, p.value                      # Pulse

# --- clients ---
c = qnxpy.open("my-service")         # name_open()
c = qnxpy.connect(pid, chid)         # ConnectAttach()
reply = c.send(b"...", reply_size=4096, timeout=None)   # MsgSend; reply cut to status bytes
# Named channels answer name_open()'s _IO_CONNECT for you, so as in C, a message's first 16 bits
# (its type) must be above _IO_MAX (0x1FF) once it is as long as a connect header (~40 bytes).
status, buf = c.send(b"...", raw=True)                   # for C servers that reply EOK + data
c.pulse(code, value)                 # MsgSendPulse, code 0..127

# --- resource managers ---
rm = qnxpy.ResMgr("/dev/x", mode=0o666, events=False, devctl=False)
for req in rm:                       # or rm.wait(timeout) -> Request | None
    req.kind                         # "read" | "write" | "devctl" (devctl=True) | "open" | "close" (events=True)
    req.reply(content)               # read: whole file content; sliced at the fd's offset
    req.reply_stream(chunk)          # read: raw bytes, no slicing (endless streams)
    req.reply(n=None)                # write: bytes accepted (default all)
    req.reply(data=b"", ret=0)       # devctl: copied back to the caller; devctl() returns EOK, *info = ret
    req.error(errno.EIO)             # any kind: the client's call fails with that errno
    req.data, req.text, req.nbytes, req.offset, req.pid, req.dcmd
rm.open_count; rm.close()

# --- client side of devctl (CPython and MicroPython) ---
info, buf = qnxpy.devctl(fd, dcmd, data=b"", size=None)   # qnxpy.DEVDIR_TO/FROM/TOFROM for dcmd

qnxpy.set_priority(prio, policy=qnxpy.SCHED_RR); qnxpy.get_priority()   # CPython only
```

Every blocking call releases the GIL and honours `timeout=`, using the kernel's `TimerTimeout()`,
or the dispatch layer's timeout for `ResMgr`. An `EINTR` in the last 5% of a `send` timeout is
reported as `TimeoutError`. Signals become Python exceptions (Ctrl-C works).

`examples/qnxmock.py` adds `MockDevice(path, read=...)` on top, for tests: `.read`, `.fail`,
`.delay`, `.devctl[dcmd]`, `.writes`, `.devctls`, `.log`/`save_log()`, and `stream=True` for
frame sources. It's one pure-Python file: install it next to `qnxpy.so`. It's CPython-only
because it uses `threading`.

## Limitations

- **This is a control and test plane, not a 1 kHz safety path.** Python adds tens of µs per
  message and isn't deterministic: CPython has GC and the GIL, and MicroPython has GC pauses.
  Use it to mock, prototype, test and glue, and keep hard-real-time loops in C.
- **One request at a time per `ResMgr`.** `wait()` must be called from one thread only. If you
  need concurrency, answer quickly or use several resource managers. With `events=True`, if
  several fds close inside one dispatch only the last close event is reported (`open_count` is exact).
- **Size limits.** A `Channel` message larger than 4 KiB is fetched with `MsgRead` (tested at
  200 KB). A single `write()` to a `ResMgr` is capped at 1 MiB per request (clients see a short
  write and continue), and reads are bounded by the client's buffer.
- **MicroPython `Channel` holds one message at a time.** Receiving the next message fails an
  unanswered previous one with `EIO` (CPython can hold many). Call `receive()` from one thread
  per channel. MicroPython threads have no GIL here, so don't share mutable state between them
  without a lock.
- **`read`, `write` and (opt-in) `devctl` reach Python.** `select`/`poll` notification,
  directories, `mmap`, and `pread()`/`pwrite()` (`_IO_XTYPE_OFFSET`) aren't supported yet; they get `ENOSYS` or the iofunc default.
  **Roadmap:** `ionotify` (so clients using `select`/`poll`, as most CAN and middleware stacks
  do, can be tested), directories, then jitter profiles on `MockDevice.delay`.
- **`MockDevice` polls for shutdown, not for requests.** Its loop waits with a 100 ms timeout so
  `close()` can stop it; requests are answered as soon as they arrive.
- **No real hardware yet.** Everything ran under QEMU (x86_64 TCG and the Raspberry Pi 4 BSP on
  `raspi4b`). Timing numbers are for comparing rows, not absolutes.
- **Timed-out `ResMgr` clients wait for the handler.** A client whose `read()` times out or is
  signalled stays blocked until the Python handler answers, because the unblock pulse is only
  seen between requests. Keep handlers short.
- **`ResMgr` needs root**, or a process granted `PROCMGR_AID_PATHSPACE` with `procmgr_ability()`,
  to register a path. The message-passing APIs don't.
- **Watch out for self-calls.** A process may `open()` its own path (we pass `_RESMGR_FLAG_SELF`), but only
  while another thread is running the `ResMgr` loop; otherwise it deadlocks.
- **MicroPython threads run without a GIL.** A blocking call blocks only its own thread (patch
  `0003` lets the GC scan it there). Signals still interrupt it, and Ctrl-C raises `KeyboardInterrupt`.
- **aarch64 is emulated, and only a smoke test.** It runs on QEMU's Raspberry Pi 4, not a real
  board. That image has no CPython, so the CPython and MCP tests run on x86_64 only. On aarch64 the
  MicroPython port, C tools, resource managers, HIL thermostat and GC fix are checked.
- **MicroPython's POSIX poll fast path is off on QNX**, because QNX's `POLL*` bit values differ
  from MicroPython's. `select.poll` works through the generic path (slightly slower for many fds).

## Repository layout

```
src/qnxpy_core.[ch]    interpreter-independent resmgr core (deferred replies)
src/qnxpy_cpython.c    CPython 3.13 extension: module `qnxpy`
micropython/qnx/       MicroPython user C module: module `qnx`
ports/micropython/     qnx-ports build-files recipe + the QNX patches for upstream MicroPython
examples/              sensor.py, echo_server.py (both interpreters), sensor_c.c (same sensor in C),
                       qnxmsg.c (plain C client), thermostat.c + test_thermostat.py + qnxmock.py (HIL)
mcp/                   qnx_mcp.py (MCP server for AI assistants), mcp_session.py (replay client)
tools/                 qnxbench.c + bench.py, loc.py, vm.sh / run-qemu.sh (VM helpers)
tools/rpi4/            aarch64: Raspberry Pi 4 image + QEMU boot + smoke test
tests/                 on-target tests (unittest; pytest isn't on the image)
docs/                  codelab, recorded results
demo.sh                the 3-minute demo, step by step
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Bugs and ideas are welcome as GitHub issues.

## License

Apache-2.0. The MicroPython patches are offered under MicroPython's MIT licence.
