# qnx_mcp: let an AI assistant test a live QNX system

`qnx_mcp.py` is a [Model Context Protocol](https://modelcontextprotocol.io) server that runs
**on the QNX target**, on the Python 3.13 that ships with SDP 8.0. It is built on qnxpy, adds
no dependencies, and speaks MCP over stdio, so your assistant on the workstation starts it
over `ssh`. It needs no API key and no cloud service, and it should work with any stdio MCP client
(tested with Claude Code; Claude Desktop, Cursor and VS Code use the same configuration).

With it, an assistant can:

- **look** at the system: devices in `/dev`, `read()` a device, processes with their
  SEND / RECEIVE / REPLY states, and **why a process is stuck** (`qnx_blocked_on` follows
  the blocking chain to the server that hasn't replied);
- **talk** to it: `write()`, `devctl()` (and decode a `dcmd`), `MsgSend` and pulses to
  `name_attach` services;
- **fake hardware** with `MockDevice`: create `/dev/sensor`, change what it returns, inject an
  `errno`, and see every write and `devctl` a program sent;
- **run** the program under test against those mocks.

Read-only unless you opt in (reads can still have side effects on real drivers, such as
consume-on-read devices; use mocks for anything you don't own): `--allow-write` enables writes, `devctl`, `MsgSend`,
pulses and mocks; `--allow-exec` enables `qnx_run`. Mocks refuse to shadow an existing path.
Every call that messages a device or service (`read`, `write`, `devctl`, `MsgSend`, pulses,
the `stat`s behind `qnx_list_devices`) runs in a short-lived helper process with a timeout, and
`qnx_run` abandons a program that outlives its timeout, so a misbehaving
resource manager can't hang the session. (We observed on QNX 8.0 that while one thread of a process
is REPLY-blocked, `fork()` in that process blocks too, so a helper thread is not enough.)

## Connect it

Copy the files to the target (`tools/vm.sh push` from the repo root does it), then add the
server to your MCP client: `claude_desktop_config.json` for Claude Desktop, `.mcp.json` for
Claude Code, `.cursor/mcp.json` for Cursor. The entry looks the same in each (add
`"-i", "path/to/key"` to `args` if your key isn't the default):

```json
{
  "mcpServers": {
    "qnx": {
      "command": "ssh",
      "args": ["-p", "2222", "root@localhost",
               "cd /tmp/qnxpy && PYTHONPATH=. python3 qnx_mcp.py --allow-write --allow-exec"]
    }
  }
}
```

Then ask, for example: *"Test /tmp/qnxpy/thermostat_v1 against mocked hardware. It reads
/dev/sensor and drives the heater with devctl. Look for unsafe behaviour."*

Without an MCP client, `mcp_session.py` replays a list of tool calls and prints a transcript:

```sh
python3 mcp/mcp_session.py -- ssh -p 2222 root@localhost \
    'cd /tmp/qnxpy && PYTHONPATH=. python3 qnx_mcp.py --allow-write --allow-exec' \
    < mcp/sessions/thermostat.calls
```

## Example: reproducing a fail-unsafe bug

`thermostat_v1` is the example thermostat as committed before qnx_mcp existed (commit
a751c5c). [`sessions/thermostat.calls`](sessions/thermostat.calls) is a scripted session of the
tool calls an assistant makes to test it as a black box, and
[`docs/results/mcp-session-x86_64.txt`](../docs/results/mcp-session-x86_64.txt) is its output on
QEMU (only the server's own pid is replaced by a placeholder):

1. The session mocks `/dev/sensor` and `/dev/heater` and runs the binary. The heater rejects an
   unknown command, so it reads the mock's log, decodes `0x80040542` as
   `__DIOT(_DCMD_MISC, 0x42, int)` and makes the mock accept it.
2. It walks the normal branches (cold, warm, hot) and checks the `int` sent each time.
3. It injects faults. `EIO` is reported correctly (exit 3), but a sensor that answers `ERR`
   is read as **0.0 °C**: the heater is switched **ON**, and the exit code is 0. A broken
   sensor makes the heater run unchecked. `nan` silently holds the last heater state.

The fix (`examples/thermostat.c`) parses strictly and treats any implausible reading as a
fault: heater **off**, exit 5. Regression tests in `examples/test_thermostat.py` cover both
builds, and the end of the same session verifies the fixed binary.

## Example: a live, unscripted session

[`docs/results/mcp-live-x86_64.txt`](../docs/results/mcp-live-x86_64.txt) is the unedited log
of an AI assistant given only an open task ("something serves /dev/sensor: what is it, and can
any input put it in a bad state?") and this server, read/write but no exec. It found that one
`nan` write poisoned `sensor_c` for good and that `30abc` was accepted (both fixed in
`examples/sensor_c.c` and `sensor.py`), and that the server ignored a misspelt argument (now
rejected: unknown or missing arguments are a tool error).

**Why is it hung?** Read-only, with a client stuck on a server that never answers
([output](../docs/results/mcp-blocked-on-x86_64.txt)), `qnx_blocked_on` reports:
*"cat (134467606) sent a message that python3 (134455317) received but has not answered yet"*
and *"python3 (134455317) is busy (NANOSLEEP), not receiving: the handler for that request has not replied"*.

## Tools

| tool | needs | what it does |
|---|---|---|
| `qnx_system_info` | | QNX release, machine, and what this server allows |
| `qnx_list_devices` | | entries of `/dev` (or another directory), with kind and mode |
| `qnx_read` | | `open()` + `read()`, with a timeout |
| `qnx_processes` | | threads with state and the pid each blocked thread waits for |
| `qnx_blocked_on` | | follows a process's SEND/REPLY chain and explains it |
| `qnx_write` | `--allow-write` | `open()` + `write()` text or hex |
| `qnx_devctl` | `--allow-write` | `devctl()`, with the `dcmd` decoded (any devctl may change state, so all need the flag) |
| `qnx_send`, `qnx_pulse` | `--allow-write` | `MsgSend` / pulse to a `name_attach` service |
| `qnx_mock_start`, `_set`, `_stop` | `--allow-write` | mock devices served by `MockDevice`; `delay_ms` answers late (timing faults); bad handler input fails the request with `EIO` instead of killing the mock |
| `qnx_mock_log` | (`clear` needs `--allow-write`) | what a program wrote and sent to a mock, and whether the mock is alive |
| `qnx_run` | `--allow-exec` | run a program, capture exit code and output |

Tests: `tests/test_mcp.py` (13) drives the server over stdio exactly like a client, including a
deliberately stuck resource manager that `qnx_read` must time out on and `qnx_blocked_on` must
name.
