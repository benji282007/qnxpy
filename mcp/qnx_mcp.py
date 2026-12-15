#!/usr/bin/env python3
"""qnx_mcp - let an AI assistant inspect and test a live QNX system.

A Model Context Protocol (MCP) server that runs *on the QNX target*, on the
CPython that ships with SDP 8.0, using qnxpy. It speaks MCP over stdio
(newline-delimited JSON-RPC 2.0), so an assistant on your workstation starts
it through ssh. No API keys, no extra packages, no network service.

    ssh -p 2222 root@localhost 'cd /tmp/qnxpy && PYTHONPATH=. python3 qnx_mcp.py'

Read-only by default. Opt in to more with flags:
    --allow-write   write to devices, devctl, MsgSend/pulses, run mock devices
    --allow-exec    run programs (e.g. the C binary under test)

Tools (see TOOLS below for the schemas):
    qnx_system_info, qnx_list_devices, qnx_read, qnx_processes, qnx_blocked_on
    qnx_write, qnx_devctl, qnx_send, qnx_pulse                       (--allow-write)
    qnx_mock_start, qnx_mock_set, qnx_mock_log, qnx_mock_stop        (--allow-write)
    qnx_run                                                          (--allow-exec)

SPDX-License-Identifier: Apache-2.0
"""
import errno
import json
import os
import subprocess
import sys
import threading

import qnxpy

try:
    from qnxmock import MockDevice
except ImportError:                       # qnxmock.py not copied next to us
    MockDevice = None

SERVER_INFO = {"name": "qnx-mcp", "version": qnxpy.__version__}
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
IO_TIMEOUT = 3.0                          # seconds before a device counts as stuck
MAX_OUTPUT = 16384
MAX_STRAGGLERS = 8                        # killed helpers still waiting on a stuck server


class ToolError(Exception):
    """Reported to the model as a tool result with isError=true."""


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _isolated(op, timeout, what):
    """Run one device operation in a short-lived helper process.

    On QNX a client stays REPLY-blocked until the server answers, so a
    misbehaving resource manager could hang us. A thread is not enough: while
    any thread of a process is REPLY-blocked, fork() in that process blocks
    too, so one stuck read would freeze every later pidin/qnx_run. A helper
    process is abandoned instead: it exits once the stuck server answers or dies.
    """
    _reap()
    if len(_STRAGGLERS) >= MAX_STRAGGLERS:
        raise ToolError("%d earlier device calls are still stuck on unresponsive servers; "
                        "fix or kill those servers first (see qnx_processes)" % len(_STRAGGLERS))
    p = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--io-helper"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        out, err = p.communicate(json.dumps(op), timeout=timeout)
        r = subprocess.CompletedProcess(p.args, p.returncode, out, err)
    except subprocess.TimeoutExpired:
        _abandon(p)
        raise ToolError("%s did not complete within %.1f s: the server has not replied "
                        "(the caller is REPLY- or SEND-blocked on it). Use qnx_processes / "
                        "qnx_blocked_on to see which process owns it." % (what, timeout))
    try:
        res = json.loads(r.stdout)
    except ValueError:
        raise ToolError("%s failed: %s" % (what, (r.stderr or r.stdout).strip()[-500:]))
    if "errno" in res:
        e = res["errno"]
        raise ToolError("%s: %s (errno %d %s)" % (op.get("path") or op.get("name"), os.strerror(e), e,
                                                  errno.errorcode.get(e, "?")))
    if "error" in res:
        raise ToolError(res["error"])
    return res


_STRAGGLERS = []


def _abandon(p):
    """Kill p without waiting. A process REPLY-blocked on a resource manager
    whose channel asks for unblock pulses only dies when that server answers
    the unblock (or dies), so waiting here could hang the MCP session."""
    p.kill()
    for f in (p.stdin, p.stdout, p.stderr):
        try:
            if f:
                f.close()
        except Exception:
            pass
    _STRAGGLERS.append(p)


def _clamp(v, lo, hi, default):
    try:
        v = float(v) if v is not None else default
    except (TypeError, ValueError):
        raise ToolError("expected a number, got %r" % (v,))
    return min(max(v, lo), hi)


def _reap():
    _STRAGGLERS[:] = [p for p in _STRAGGLERS if p.poll() is None]


def _io_helper():
    """--io-helper: perform one operation from stdin, print a JSON result."""
    op = json.loads(sys.stdin.read())
    try:
        kind = op["op"]
        if kind == "read":
            fd = os.open(op["path"], os.O_RDONLY)
            try:
                res = {"data": os.read(fd, op["n"]).hex()}
            finally:
                os.close(fd)
        elif kind == "write":
            fd = os.open(op["path"], os.O_WRONLY)
            try:
                res = {"written": os.write(fd, bytes.fromhex(op["data"]))}
            finally:
                os.close(fd)
        elif kind == "listdir":
            res = {"names": sorted(os.listdir(op["dir"]))}
        elif kind == "stat_dir":
            res = {"entries": []}
            for n in sorted(os.listdir(op["dir"])):
                try:
                    st = os.stat(os.path.join(op["dir"], n))
                    m = st.st_mode & 0o170000
                    kind_ = "char" if m == 0o020000 else "dir" if m == 0o040000 else "file"
                    res["entries"].append({"name": n, "kind": kind_, "mode": oct(st.st_mode & 0o777)})
                except OSError:
                    res["entries"].append({"name": n, "kind": "?"})
        elif kind == "devctl":
            fd = os.open(op["path"], op["mode"])
            try:
                ret, out = qnxpy.devctl(fd, op["dcmd"], bytes.fromhex(op["data"]), op["size"])
                res = {"ret": ret, "data": out.hex()}
            finally:
                os.close(fd)
        elif kind == "send":
            with qnxpy.open(op["name"]) as c:
                st, out = c.send(bytes.fromhex(op["data"]), op["reply_size"], None, True)
            res = {"status": st, "data": out.hex()}
        elif kind == "pulse":
            with qnxpy.open(op["name"]) as c:
                c.pulse(op["code"], op["value"])
            res = {"sent": True}
        else:
            res = {"error": "unknown op %r" % kind}
    except OSError as e:
        res = {"errno": e.errno}
    sys.stdout.write(json.dumps(res))


def _oserror(e, path):
    return ToolError("%s: %s (errno %d %s)" % (path, e.strerror, e.errno,
                                               errno.errorcode.get(e.errno, "?")))


def _text(data):
    if isinstance(data, bytes):
        try:
            return data.decode()
        except UnicodeDecodeError:
            return "hex:" + data.hex()
    return str(data)


def _bytes_arg(args, key="data", hex_key="data_hex"):
    if args.get(hex_key) is not None:
        return bytes.fromhex(args[hex_key])
    return str(args.get(key, "")).encode()


def _need_payload(args):
    """qnx_write and qnx_send must say what to send: no silent empty writes."""
    if (args.get("data") is None) == (args.get("data_hex") is None):
        raise ToolError("give exactly one of data (text) or data_hex")


def _int_arg(v):
    if isinstance(v, str):
        return int(v, 0)                  # accepts 0x... too
    return int(v)


def _dcmd_list(v):
    if not isinstance(v, list):
        raise ToolError("accept_devctl must be a list of dcmds")
    try:
        return [_int_arg(k) & 0xFFFFFFFF for k in v]
    except (TypeError, ValueError):
        raise ToolError("accept_devctl entries must be integers or 0x strings")


def _dcmd_info(dcmd):
    d = dcmd & 0xC0000000
    direction = {0: "none", 0x80000000: "to device", 0x40000000: "from device",
                 0xC0000000: "to+from device"}[d]
    return {"dcmd": "0x%08x" % dcmd, "direction": direction,
            "size": (dcmd >> 16) & 0x3FFF, "class": (dcmd >> 8) & 0xFF, "cmd": dcmd & 0xFF}


def _pidin():
    out = subprocess.run(["pidin", "-F", "%a %b %N %J %B"], capture_output=True,
                         text=True, timeout=10).stdout
    rows = []
    for line in out.splitlines()[1:]:
        f = line.split()
        if len(f) < 4:
            continue
        rows.append({"pid": int(f[0]), "tid": int(f[1]), "name": f[2], "state": f[3],
                     "blocked_on": f[4] if len(f) > 4 else ""})
    return rows


# ---------------------------------------------------------------------------
# tools
# ---------------------------------------------------------------------------
class QnxTools:
    def __init__(self, allow_write=False, allow_exec=False):
        self.allow_write = allow_write
        self.allow_exec = allow_exec
        self.mocks = {}

    # -- read-only ---------------------------------------------------------
    def qnx_system_info(self, args):
        u = os.uname()
        return {"os": u.sysname, "release": u.release, "version": u.version,
                "machine": u.machine, "node": u.nodename, "pid": os.getpid(),
                "python": sys.version.split()[0], "qnxpy": qnxpy.__version__,
                "allow_write": self.allow_write, "allow_exec": self.allow_exec,
                "mocks": sorted(self.mocks)}

    def qnx_list_devices(self, args):
        d = str(args.get("dir", "/dev"))
        # stat() is a message to each entry's server, so it runs in a helper;
        # if one server is stuck, fall back to names from the path manager.
        try:
            entries = _isolated({"op": "stat_dir", "dir": d}, 5.0, "listing %s" % d)["entries"]
            note = None
        except ToolError as e:
            # names only; that too goes through a helper, since `dir` could
            # itself be served by the stuck server
            names = _isolated({"op": "listdir", "dir": d}, 3.0, "listing %s" % d)["names"]
            entries = [{"name": n, "kind": "?"} for n in names]
            note = "details unavailable: %s" % e
        for e in entries:
            e["mock"] = os.path.join(d, e["name"]) in self.mocks
        res = {"dir": d, "entries": entries}
        if note:
            res["note"] = note
        return res

    def qnx_read(self, args):
        path = args["path"]
        n = int(_clamp(args.get("max_bytes"), 1, MAX_OUTPUT, 4096))
        r = _isolated({"op": "read", "path": path, "n": n},
                      _clamp(args.get("timeout"), 0.5, 60, IO_TIMEOUT), "read(%s)" % path)
        data = bytes.fromhex(r["data"])
        return {"path": path, "bytes": len(data), "text": _text(data)}

    def qnx_processes(self, args):
        rows = _pidin()
        name = args.get("name")
        if name:
            rows = [r for r in rows if name in r["name"]]
        if args.get("blocked_only"):
            rows = [r for r in rows if r["state"] in ("SEND", "REPLY", "RECEIVE", "SEM", "MUTEX", "CONDVAR")]
        return {"threads": rows[:300], "truncated": len(rows) > 300}

    def qnx_blocked_on(self, args):
        """Explain who a process is waiting for, following SEND/REPLY chains."""
        pid = int(args["pid"])
        rows = _pidin()
        by_pid = {}
        for r in rows:
            by_pid.setdefault(r["pid"], []).append(r)
        if pid not in by_pid:
            raise ToolError("no process %d" % pid)
        chain, seen, cur = [], set(), pid
        while cur in by_pid and cur not in seen:
            seen.add(cur)
            threads = by_pid[cur]
            waiting = [t for t in threads if t["state"] in ("SEND", "REPLY")]
            name = threads[0]["name"]
            if not waiting:
                states = sorted({t["state"] for t in threads})
                chain.append({"pid": cur, "name": name, "states": states})
                break
            t = waiting[0]
            target = int(t["blocked_on"]) if t["blocked_on"].isdigit() else None
            chain.append({"pid": cur, "name": name, "tid": t["tid"], "state": t["state"],
                          "waiting_for_pid": target})
            if target is None:
                break
            cur = target
        explain = []
        def who(pid):
            return "%s (%d)" % (by_pid[pid][0]["name"], pid) if pid in by_pid else str(pid)
        for c in chain:
            if c.get("state") == "REPLY":
                explain.append("%s sent a message that %s received but has not answered yet"
                               % (who(c["pid"]), who(c["waiting_for_pid"])))
            elif c.get("state") == "SEND":
                explain.append("%s is waiting for %s to receive its message"
                               % (who(c["pid"]), who(c["waiting_for_pid"])))
            elif "RECEIVE" in c["states"]:
                explain.append("%s is idle, waiting for messages (RECEIVE)" % who(c["pid"]))
            else:
                explain.append("%s is busy (%s), not receiving: the handler for that request "
                               "has not replied" % (who(c["pid"]), "/".join(c["states"])))
        return {"chain": chain, "explanation": explain}

    # -- write -------------------------------------------------------------
    def _need(self, flag, what):
        if not getattr(self, flag):
            raise ToolError("%s is disabled: start qnx_mcp.py with --%s" %
                            (what, flag.replace("_", "-")))

    def qnx_write(self, args):
        self._need("allow_write", "writing to devices")
        _need_payload(args)
        path, data = args["path"], _bytes_arg(args)

        if len(data) > MAX_OUTPUT:
            raise ToolError("at most %d bytes per write" % MAX_OUTPUT)
        r = _isolated({"op": "write", "path": path, "data": data.hex()},
                      _clamp(args.get("timeout"), 0.5, 60, IO_TIMEOUT), "write(%s)" % path)
        return {"path": path, "written": r["written"], "of": len(data)}

    def qnx_devctl(self, args):
        dcmd = _int_arg(args["dcmd"]) & 0xFFFFFFFF
        info = _dcmd_info(dcmd)
        # The direction bits are a convention, not a promise: any devctl can
        # change device state, so all of them need --allow-write.
        self._need("allow_write", "devctl")
        path = args["path"]
        data = _bytes_arg(args) if dcmd & 0x80000000 else b""
        default_size = (dcmd >> 16) & 0x3FFF if dcmd & 0x40000000 else 0
        size = int(_clamp(args.get("size"), 0, MAX_OUTPUT, default_size))
        if len(data) > MAX_OUTPUT:
            raise ToolError("at most %d bytes of devctl data" % MAX_OUTPUT)
        mode = os.O_RDWR if dcmd & 0x80000000 else os.O_RDONLY
        r = _isolated({"op": "devctl", "path": path, "mode": mode, "dcmd": dcmd,
                       "data": data.hex(), "size": size},
                      _clamp(args.get("timeout"), 0.5, 60, IO_TIMEOUT), "devctl(%s)" % path)
        ret, out = r["ret"], bytes.fromhex(r["data"])
        info.update({"path": path, "dev_info": ret, "returned_hex": out.hex(),
                     "returned_text": _text(out.rstrip(b"\0"))})
        return info

    def qnx_send(self, args):
        self._need("allow_write", "MsgSend")
        _need_payload(args)
        name, data = args["name"], _bytes_arg(args)
        if len(data) > MAX_OUTPUT:
            raise ToolError("at most %d bytes per message" % MAX_OUTPUT)
        r = _isolated({"op": "send", "name": name, "data": data.hex(),
                       "reply_size": int(_clamp(args.get("reply_size"), 0, MAX_OUTPUT, 4096))},
                      _clamp(args.get("timeout"), 0.5, 60, IO_TIMEOUT), "MsgSend(%s)" % name)
        st, out = r["status"], bytes.fromhex(r["data"])
        n = st if 0 <= st <= len(out) else len(out)
        return {"name": name, "status": st, "reply_text": _text(out[:n].rstrip(b"\0")),
                "reply_hex": out[:n].hex()}

    def qnx_pulse(self, args):
        self._need("allow_write", "pulses")
        code = int(args["code"])
        if not 0 <= code <= 127:           # negative codes are reserved for the kernel
            raise ToolError("pulse code must be 0..127")
        _isolated({"op": "pulse", "name": args["name"], "code": code,
                   "value": int(args.get("value", 0))}, IO_TIMEOUT, "pulse(%s)" % args["name"])
        return {"sent": True}

    # -- mock devices --------------------------------------------------------
    def _mock(self, path):
        if path not in self.mocks:
            raise ToolError("no mock device at %s (have: %s)" % (path, sorted(self.mocks) or "none"))
        return self.mocks[path]

    def qnx_mock_start(self, args):
        self._need("allow_write", "mock devices")
        if MockDevice is None:
            raise ToolError("qnxmock.py is not installed next to qnx_mcp.py")
        path = str(args["path"])
        # exactly /dev/<name>: no subdirectories, "..", or trailing slashes
        if os.path.dirname(path) != "/dev" or os.path.normpath(path) != path or \
                os.path.basename(path) in ("", ".", ".."):
            raise ToolError("mock devices must be /dev/<name>")
        if path in self.mocks:
            raise ToolError("%s is already mocked" % path)
        read = args.get("read", "")
        if not isinstance(read, str):
            raise ToolError("read must be a string")
        dcmds = _dcmd_list(args.get("accept_devctl", []))   # validate before creating anything
        # Listing /dev asks the process manager, never a device's own server.
        if os.path.basename(path) in os.listdir("/dev"):
            raise ToolError("%s already exists: refusing to shadow a real device" % path)
        try:
            m = MockDevice(path, read=read)
        except OSError as e:
            raise _oserror(e, path)
        for k in dcmds:
            m.devctl[k] = None
        self.mocks[path] = m
        return {"path": path, "read": m.read, "accept_devctl": ["0x%08x" % k for k in m.devctl]}

    def qnx_mock_set(self, args):
        self._need("allow_write", "mock devices")
        m = self._mock(args["path"])
        if "read" in args:
            if not isinstance(args["read"], str):
                raise ToolError("read must be a string")
            m.read = args["read"]
        if "fail_errno" in args:
            e = args["fail_errno"]
            if isinstance(e, bool):
                raise ToolError("fail_errno must be an errno name, a number or null")
            if e in (None, 0, ""):
                m.fail = None
            else:
                code = e if isinstance(e, int) else {v: k for k, v in errno.errorcode.items()}.get(str(e).upper())
                if code not in errno.errorcode:
                    raise ToolError("unknown errno %r (use a name such as EIO, or a number)" % (e,))
                m.fail = code
        if "delay_ms" in args:
            d = args["delay_ms"]
            if d is not None and (isinstance(d, bool) or not isinstance(d, (int, float)) or not 0 <= d <= 10000):
                raise ToolError("delay_ms must be 0..10000 or null")
            m.delay = d / 1000.0 if d else None
        for k in _dcmd_list(args.get("accept_devctl", [])):
            m.devctl[k] = None
        return {"path": m.path, "read": m.read, "fail": m.fail,
                "delay_ms": round(m.delay * 1000) if m.delay else None}

    def qnx_mock_log(self, args):
        m = self._mock(args["path"])
        if args.get("clear"):
            self._need("allow_write", "clearing a mock's log")
        log = {"path": m.path, "alive": m.alive,
               "handler_errors": [repr(e) for e in m.handler_errors],
               "writes": [_text(w) for w in m.writes],
               "devctls": [dict(_dcmd_info(c), data_hex=d.hex()) for c, d in m.devctls]}
        if args.get("clear"):
            m.writes.clear()
            m.devctls.clear()
        return log

    def qnx_mock_stop(self, args):
        self._need("allow_write", "mock devices")
        m = self._mock(args["path"])
        m.close()
        del self.mocks[args["path"]]
        return {"stopped": args["path"]}

    # -- exec ----------------------------------------------------------------
    def qnx_run(self, args):
        self._need("allow_exec", "running programs")
        argv = args["argv"]
        if not isinstance(argv, list) or not argv:
            raise ToolError("argv must be a non-empty list")
        timeout = _clamp(args.get("timeout"), 0.5, 120, 10)
        _reap()
        if len(_STRAGGLERS) >= MAX_STRAGGLERS:
            raise ToolError("too many earlier calls are stuck on unresponsive servers")
        try:
            p = subprocess.Popen([str(a) for a in argv], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as e:
            raise _oserror(e, argv[0])
        try:
            out, err = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _abandon(p)                    # it may be REPLY-blocked: don't wait for it
            raise ToolError("%s did not finish within %.1f s (it may be blocked on a server; "
                            "see qnx_processes)" % (argv[0], timeout))
        dec = lambda b: b[-MAX_OUTPUT:].decode("utf-8", "replace")
        return {"exit_code": p.returncode, "stdout": dec(out), "stderr": dec(err)}

    def close(self):
        for m in list(self.mocks.values()):
            try:
                m.close()
            except Exception:
                pass
        self.mocks.clear()


def _obj(props, required=()):
    return {"type": "object", "properties": props, "required": list(required)}


S = {"type": "string"}
N = {"type": "number"}
I = {"type": "integer"}
TOOLS = [
    ("qnx_system_info", "QNX version, machine, and which actions this server allows.", _obj({}), True),
    ("qnx_list_devices", "List entries in a directory of the QNX path space (default /dev).",
     _obj({"dir": S}), True),
    ("qnx_read", "open()+read() a device or file. Times out instead of hanging if its server never replies.",
     _obj({"path": S, "max_bytes": I, "timeout": N}, ["path"]), True),
    ("qnx_processes", "Processes and threads with their state (RUNNING, RECEIVE, SEND, REPLY, ...) and "
     "the pid each blocked thread waits for. Filter by name substring or blocked_only.",
     _obj({"name": S, "blocked_only": {"type": "boolean"}}), True),
    ("qnx_blocked_on", "Follow a process's SEND/REPLY blocking chain and explain who it is waiting for.",
     _obj({"pid": I}, ["pid"]), True),
    ("qnx_write", "open()+write() text or hex bytes to a device. Needs --allow-write.",
     _obj({"path": S, "data": S, "data_hex": S, "timeout": N}, ["path"]), False),
    ("qnx_devctl", "devctl() on a device. dcmd is an int or 0x string (__DIOT/__DIOF encoding: "
     "0x80000000=to device, 0x40000000=from device, size<<16, class<<8, cmd). "
     "Needs --allow-write (any devctl may change device state).",
     _obj({"path": S, "dcmd": {"type": ["integer", "string"]}, "data": S, "data_hex": S,
           "size": I, "timeout": N}, ["path", "dcmd"]), False),
    ("qnx_send", "MsgSend to a name_attach() service (name_open). Needs --allow-write.",
     _obj({"name": S, "data": S, "data_hex": S, "reply_size": I, "timeout": N}, ["name"]), False),
    ("qnx_pulse", "MsgSendPulse to a named service. Needs --allow-write.",
     _obj({"name": S, "code": I, "value": I}, ["name", "code"]), False),
    ("qnx_mock_start", "Create a mock device under /dev served by this process (qnxpy resource manager). "
     "read = what read() returns; accept_devctl = dcmds it acknowledges. Needs --allow-write.",
     _obj({"path": S, "read": S, "accept_devctl": {"type": "array", "items": {"type": ["integer", "string"]}}},
          ["path"]), False),
    ("qnx_mock_set", "Change a mock: new read content, fail_errno (e.g. 'EIO', or null to stop failing), "
     "delay_ms (answer every request late: timing faults), more accepted dcmds.",
     _obj({"path": S, "read": S, "fail_errno": {"type": ["string", "integer", "null"]},
           "delay_ms": {"type": ["number", "null"]},
           "accept_devctl": {"type": "array", "items": {"type": ["integer", "string"]}}}, ["path"]), False),
    ("qnx_mock_log", "What programs wrote and which devctls they sent to a mock (clear needs --allow-write).",
     _obj({"path": S, "clear": {"type": "boolean"}}, ["path"]), False),
    ("qnx_mock_stop", "Remove a mock device. Needs --allow-write.", _obj({"path": S}, ["path"]), "destructive"),
    ("qnx_run", "Run a program on the target and capture its output. Needs --allow-exec.",
     _obj({"argv": {"type": "array", "items": S}, "timeout": N}, ["argv"]), False),
]


SCHEMAS = {t[0]: t[2] for t in TOOLS}


def _check_args(name, args):
    """Reject unknown and missing arguments, so a misspelt key is an error
    instead of being silently ignored (e.g. "text" for "data" sent an empty write)."""
    schema = SCHEMAS[name]
    unknown = sorted(set(args) - set(schema["properties"]))
    if unknown:
        raise ToolError("unknown argument(s) %s; %s takes: %s" % (
            ", ".join(unknown), name, ", ".join(schema["properties"]) or "no arguments"))
    missing = [k for k in schema["required"] if args.get(k) is None]
    if missing:
        raise ToolError("missing required argument(s): %s" % ", ".join(missing))


# ---------------------------------------------------------------------------
# MCP / JSON-RPC over stdio
# ---------------------------------------------------------------------------
class Server:
    def __init__(self, tools, out=sys.stdout):
        self.tools = tools
        self.out = out
        self.lock = threading.Lock()

    def send(self, msg):
        with self.lock:
            self.out.write(json.dumps(msg, separators=(",", ":")) + "\n")
            self.out.flush()

    def tool_list(self):
        res = []
        for name, desc, schema, read_only in TOOLS:
            ann = {"readOnlyHint": read_only is True}
            if read_only == "destructive":
                ann["destructiveHint"] = True
            res.append({"name": name, "description": desc, "inputSchema": schema,
                        "annotations": ann})
        return res

    def handle(self, req):
        method, params = req.get("method"), req.get("params") or {}
        if method == "initialize":
            v = params.get("protocolVersion")
            return {"protocolVersion": v if v in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": SERVER_INFO,
                    "instructions": "Tools to inspect and test a live QNX Neutrino system. "
                                    "Devices are resource managers reached by message passing; "
                                    "a client stuck in REPLY state is waiting for a server's answer "
                                    "(see qnx_blocked_on). Use qnx_mock_* to fake hardware for a "
                                    "C program under test, then qnx_run it."}
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": self.tool_list()}
        if method == "tools/call":
            name = params.get("name")
            fn = getattr(self.tools, name, None) if name and name.startswith("qnx_") else None
            if fn is None:
                raise JsonRpcError(-32602, "unknown tool: %s" % name)
            try:
                args = params.get("arguments") or {}
                if not isinstance(args, dict):
                    raise ToolError("arguments must be an object")
                _check_args(name, args)
                result = fn(args)
                return {"content": [{"type": "text", "text": json.dumps(result, indent=1)}],
                        "structuredContent": result, "isError": False}
            except Exception as e:       # every tool failure is a tool result, per MCP
                msg = ("missing argument %s" % e if isinstance(e, KeyError) else
                       str(e) if isinstance(e, ToolError) else "%s: %s" % (type(e).__name__, e))
                return {"content": [{"type": "text", "text": msg}], "isError": True}
        raise JsonRpcError(-32601, "method not found: %s" % method)

    def serve(self, inp=sys.stdin):
        for line in inp:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except ValueError:
                self.send({"jsonrpc": "2.0", "id": None,
                           "error": {"code": -32700, "message": "parse error"}})
                continue
            if not isinstance(req, dict):
                self.send({"jsonrpc": "2.0", "id": None,
                           "error": {"code": -32600, "message": "invalid request (batches are not supported)"}})
                continue
            if "id" not in req:          # notification (e.g. notifications/initialized)
                continue
            try:
                self.send({"jsonrpc": "2.0", "id": req["id"], "result": self.handle(req)})
            except JsonRpcError as e:
                self.send({"jsonrpc": "2.0", "id": req["id"],
                           "error": {"code": e.code, "message": e.message}})
            except Exception as e:       # never kill the session
                self.send({"jsonrpc": "2.0", "id": req["id"],
                           "error": {"code": -32603, "message": "%s: %s" % (type(e).__name__, e)}})


class JsonRpcError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--io-helper"]:
        return _io_helper()
    tools = QnxTools(allow_write="--allow-write" in argv, allow_exec="--allow-exec" in argv)
    # stdout carries the protocol: keep everything else off it
    proto_out = os.fdopen(os.dup(1), "w", buffering=1)
    os.dup2(2, 1)
    try:
        Server(tools, proto_out).serve()
    finally:
        tools.close()


if __name__ == "__main__":
    main()
