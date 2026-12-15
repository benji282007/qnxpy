# qnx_mcp: let an AI assistant test a live QNX system

`qnx_mcp.py` is a [Model Context Protocol](https://modelcontextprotocol.io) server that runs
**on the QNX target**, on the Python 3.13 that ships with SDP 8.0. It is built on qnxpy, adds
no dependencies, and speaks MCP over stdio, so your assistant on the workstation starts it
over `ssh`. It needs no API key and no cloud service, and it works with any MCP client
(Claude Desktop, Claude Code, Cursor, VS Code, ...).

With it, an assistant can:

- **look** at the system: devices in `/dev`, `read()` a device, processes with their
  SEND / RECEIVE / REPLY states, and **why a process is stuck** (`qnx_blocked_on` follows
  the blocking chain to the server that hasn't replied);
- **talk** to it: `write()`, `devctl()` (and decode a `dcmd`), `MsgSend` and pulses to
  `name_attach` services;
- **fake hardware** with `MockDevice`: create `/dev/sensor`, change what it returns, inject an
  `errno`, and see every write and `devctl` a program sent;
- **run** the program under test against those mocks.

Read-only unless you opt in: `--allow-write` enables writes, `devctl` with data, `MsgSend`,
pulses and mocks; `--allow-exec` enables `qnx_run`. Mocks refuse to shadow an existing path.
Every device call runs in a short-lived helper process with a timeout, so a misbehaving
resource manager can't hang the session. (On QNX, while one thread of a process is
REPLY-blocked, `fork()` in that process blocks too, so a helper thread is not enough.)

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

## What an assistant found with it

[`docs/results/mcp-session-x86_64.txt`](../docs/results/mcp-session-x86_64.txt) is a recorded
session against `thermostat_v1`, the first release of the example thermostat, treated as a
black box:

1. It mocked `/dev/sensor` and `/dev/heater` and ran the binary. The heater rejected an
   unknown command, so it read the mock's log, decoded `0x80040542` as
   `__DIOT(_DCMD_MISC, 0x42, int)` and made the mock accept it.
2. It walked the normal branches (cold, warm, hot) and checked the `int` sent each time.
3. It injected faults. `EIO` was reported correctly (exit 3), but a sensor that answers `ERR`
   was read as **0.0 °C**: the heater was switched **ON**, and the exit code was 0. A broken
   sensor made the heater run unchecked. `nan` silently held the last heater state.

The fix (`examples/thermostat.c`) parses strictly and treats any implausible reading as a
fault: heater **off**, exit 5. Regression tests in `examples/test_thermostat.py` cover both
builds, and the end of the same session verifies the fixed binary.

## Tools

| tool | needs | what it does |
|---|---|---|
| `qnx_system_info` | | QNX release, machine, and what this server allows |
| `qnx_list_devices` | | entries of `/dev` (or another directory), with kind and mode |
| `qnx_read` | | `open()` + `read()`, with a timeout |
| `qnx_processes` | | threads with state and the pid each blocked thread waits for |
| `qnx_blocked_on` | | follows a process's SEND/REPLY chain and explains it |
| `qnx_write` | `--allow-write` | `open()` + `write()` text or hex |
| `qnx_devctl` | `--allow-write` to send data | `devctl()`, with the `dcmd` decoded |
| `qnx_send`, `qnx_pulse` | `--allow-write` | `MsgSend` / pulse to a `name_attach` service |
| `qnx_mock_start`, `_set`, `_log`, `_stop` | `--allow-write` | mock devices served by `MockDevice` |
| `qnx_run` | `--allow-exec` | run a program, capture exit code and output |

Tests: `tests/test_mcp.py` (9) drives the server over stdio exactly like a client, including a
deliberately stuck resource manager that `qnx_read` must time out on and `qnx_blocked_on` must
name.
