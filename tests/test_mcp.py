"""Tests for mcp/qnx_mcp.py, driven exactly like an MCP client would:
JSON-RPC lines over the server's stdin/stdout. Run on QNX:
    python3 -m unittest -v test_mcp
"""
import json, os, subprocess, sys, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, "qnx_mcp.py")
THERMOSTAT = os.path.join(HERE, "thermostat")
DCMD_HEATER_SET = 0x80000000 | (4 << 16) | (0x05 << 8) | 0x42


class Client:
    def __init__(self, *flags):
        env = dict(os.environ, PYTHONPATH=HERE)
        self.p = subprocess.Popen([sys.executable, SERVER, *flags], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        self.n = 0

    def rpc(self, method, params=None):
        self.n += 1
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method,
                                       "params": params or {}}) + "\n")
        self.p.stdin.flush()
        msg = json.loads(self.p.stdout.readline())
        assert msg["id"] == self.n, msg
        return msg

    def call(self, tool, **args):
        r = self.rpc("tools/call", {"name": tool, "arguments": args})["result"]
        return r, json.loads(r["content"][0]["text"]) if not r["isError"] else r["content"][0]["text"]

    def close(self):
        self.p.stdin.close()
        self.p.wait(10)
        self.p.stdout.close()
        self.p.stderr.close()


class McpProtocol(unittest.TestCase):
    def setUp(self):
        self.c = Client()
        self.addCleanup(self.c.close)

    def test_initialize_and_list(self):
        r = self.c.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                      "clientInfo": {"name": "test", "version": "1"}})["result"]
        self.assertEqual(r["protocolVersion"], "2025-06-18")
        self.assertEqual(r["serverInfo"]["name"], "qnx-mcp")
        self.c.p.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        names = [t["name"] for t in self.c.rpc("tools/list")["result"]["tools"]]
        for n in ("qnx_read", "qnx_devctl", "qnx_blocked_on", "qnx_mock_start", "qnx_run"):
            self.assertIn(n, names)

    def test_malformed_input_keeps_session_alive(self):
        for line in ("5", "null", "[1,2]", "{not json"):
            self.c.p.stdin.write(line + "\n")
            self.c.p.stdin.flush()
            self.assertIn(json.loads(self.c.p.stdout.readline())["error"]["code"], (-32600, -32700))
        r, text = self.c.call("qnx_read", path="/dev/null", max_bytes="lots")
        self.assertTrue(r["isError"])
        self.assertEqual(self.c.rpc("ping")["result"], {})

    def test_unknown_method_and_tool(self):
        self.assertEqual(self.c.rpc("nope")["error"]["code"], -32601)
        self.assertEqual(self.c.rpc("tools/call", {"name": "rm_rf"})["error"]["code"], -32602)

    def test_read_only_by_default(self):
        r, text = self.c.call("qnx_write", path="/dev/null", data="x")
        self.assertTrue(r["isError"])
        self.assertIn("--allow-write", text)
        r, text = self.c.call("qnx_devctl", path="/dev/null", dcmd="0x40040101")
        self.assertIn("--allow-write", text)
        r, text = self.c.call("qnx_run", argv=["true"])
        self.assertIn("--allow-exec", text)

    def test_system_info_and_devices(self):
        _, info = self.c.call("qnx_system_info")
        self.assertEqual(info["os"], "QNX")
        _, devs = self.c.call("qnx_list_devices")
        self.assertIn("null", [d["name"] for d in devs["entries"]])

    def test_unknown_argument_is_rejected(self):
        # A live session passed "text" instead of "data" to qnx_write, and an empty write
        # was sent. Misspelt, missing and null arguments are now errors.
        r, text = self.c.call("qnx_read", path="/dev/null", bytes=4)
        self.assertTrue(r["isError"])
        self.assertIn("unknown argument(s) bytes", text)
        self.assertIn("max_bytes", text)
        r, text = self.c.call("qnx_read")
        self.assertTrue(r["isError"])
        self.assertIn("missing required argument(s): path", text)
        r, text = self.c.call("qnx_read", path=None)
        self.assertIn("missing required argument(s): path", text)
        w = Client("--allow-write")
        self.addCleanup(w.close)
        for args in ({}, {"data": None}, {"data": "x", "data_hex": "78"}):
            r, text = w.call("qnx_write", path="/dev/null", **args)
            self.assertTrue(r["isError"], args)
            self.assertIn("exactly one of data", text)
        r, res = w.call("qnx_write", path="/dev/null", data="x")
        self.assertEqual(res["written"], 1)

    def test_errors_are_tool_errors(self):
        r, text = self.c.call("qnx_read", path="/dev/does-not-exist")
        self.assertTrue(r["isError"])
        self.assertIn("ENOENT", text)


class McpHardwareInTheLoop(unittest.TestCase):
    """The flow an AI assistant would run: mock the hardware, run the real
    C program, inspect what it did, inject a fault."""
    def setUp(self):
        self.c = Client("--allow-write", "--allow-exec")
        self.addCleanup(self.c.close)

    def test_thermostat_session(self):
        c = self.c
        _, m = c.call("qnx_mock_start", path="/dev/mcp-sensor", read="15.2\n")
        _, m = c.call("qnx_mock_start", path="/dev/mcp-heater", accept_devctl=["0x%08x" % DCMD_HEATER_SET])
        _, rd = c.call("qnx_read", path="/dev/mcp-sensor")
        self.assertEqual(rd["text"], "15.2\n")

        _, run = c.call("qnx_run", argv=[THERMOSTAT, "/dev/mcp-sensor", "/dev/mcp-heater"])
        self.assertEqual((run["exit_code"], run["stdout"]), (0, "15.2 HEAT_ON\n"), run["stderr"])
        _, log = c.call("qnx_mock_log", path="/dev/mcp-heater", clear=True)
        self.assertEqual([(d["dcmd"], d["direction"], d["data_hex"]) for d in log["devctls"]],
                         [("0x%08x" % DCMD_HEATER_SET, "to device", "01000000")])

        r, _ = c.call("qnx_mock_set", path="/dev/mcp-sensor", fail_errno="__name__")
        self.assertTrue(r["isError"])
        c.call("qnx_mock_set", path="/dev/mcp-sensor", fail_errno="EIO")
        _, run = c.call("qnx_run", argv=[THERMOSTAT, "/dev/mcp-sensor", "/dev/mcp-heater"])
        self.assertEqual(run["exit_code"], 3)
        self.assertIn("Input/output error", run["stderr"])

        _, dc = c.call("qnx_devctl", path="/dev/mcp-heater", dcmd=DCMD_HEATER_SET, data_hex="00000000")
        self.assertEqual(dc["direction"], "to device")
        for p in ("/dev/mcp-sensor", "/dev/mcp-heater"):
            c.call("qnx_mock_stop", path=p)
        self.assertFalse(os.path.exists("/dev/mcp-sensor"))

    def test_delay_injects_latency(self):
        c = self.c
        c.call("qnx_mock_start", path="/dev/mcp-slow", read="1\n")
        self.addCleanup(c.call, "qnx_mock_stop", path="/dev/mcp-slow")
        r, res = c.call("qnx_mock_set", path="/dev/mcp-slow", delay_ms=400)
        self.assertEqual(res["delay_ms"], 400)
        t0 = time.monotonic()
        _, rd = c.call("qnx_read", path="/dev/mcp-slow")
        self.assertEqual(rd["text"], "1\n")
        self.assertGreaterEqual(time.monotonic() - t0, 0.35)
        r, text = c.call("qnx_mock_set", path="/dev/mcp-slow", delay_ms=-5)
        self.assertTrue(r["isError"])

    def test_refuses_to_shadow_real_device(self):
        for p in ("/dev/null", "/dev/null/", "/dev/../tmp/x", "/dev/"):
            r, text = self.c.call("qnx_mock_start", path=p)
            self.assertTrue(r["isError"], p)

    def test_bad_mock_arguments_leave_nothing_behind(self):
        for bad in (["zz"], "0x80040542", [None]):
            r, _ = self.c.call("qnx_mock_start", path="/dev/mcp-bad", accept_devctl=bad)
            self.assertTrue(r["isError"], bad)
        self.assertNotIn("mcp-bad", os.listdir("/dev"))
        r, _ = self.c.call("qnx_mock_start", path="/dev/mcp-bad")
        self.assertFalse(r["isError"])
        r, _ = self.c.call("qnx_pulse", name="x", code=-1)
        self.assertTrue(r["isError"])
        self.c.call("qnx_mock_stop", path="/dev/mcp-bad")

    def test_stuck_server_is_diagnosed(self):
        # A resource manager that never answers reads: the tool must time out
        # and the blocking chain must point at the culprit.
        code = ("import qnxpy, time\n"
                "for r in qnxpy.ResMgr('/dev/mcp-stuck'):\n"
                "    time.sleep(3600)        # a handler that never returns\n")
        srv = subprocess.Popen([sys.executable, "-c", code], env=dict(os.environ, PYTHONPATH=HERE))
        self.addCleanup(lambda: (srv.kill(), srv.wait(5)))
        for _ in range(100):
            if "mcp-stuck" in os.listdir("/dev"):
                break
            time.sleep(0.05)
        self.assertIn("mcp-stuck", os.listdir("/dev"))
        r, text = self.c.call("qnx_read", path="/dev/mcp-stuck", timeout=2)
        self.assertTrue(r["isError"])
        self.assertIn("has not replied", text)
        cat = subprocess.Popen(["cat", "/dev/mcp-stuck"], stdout=subprocess.DEVNULL)
        # the server must die first: a REPLY-blocked client holds off SIGKILL
        self.addCleanup(lambda: (cat.kill(), srv.kill(), cat.wait(5)))
        for _ in range(100):           # wait until cat is blocked on the server
            _, ps = self.c.call("qnx_processes", name="cat")
            if any(t["pid"] == cat.pid and t["state"] in ("SEND", "REPLY") for t in ps["threads"]):
                break
            time.sleep(0.05)
        # the listing still works with a stuck server in /dev
        _, devs = self.c.call("qnx_list_devices")
        self.assertIn("mcp-stuck", [d["name"] for d in devs["entries"]])
        # ...and listing the stuck server itself times out instead of hanging
        r, text = self.c.call("qnx_list_devices", dir="/dev/mcp-stuck")
        self.assertTrue(r["isError"])
        r, text = self.c.call("qnx_mock_start", path="/dev/mcp-stuck/x")
        self.assertTrue(r["isError"])
        # a program stuck on it times out instead of hanging the session
        r, text = self.c.call("qnx_run", argv=["cat", "/dev/mcp-stuck"], timeout=1)
        self.assertTrue(r["isError"])
        _, chain = self.c.call("qnx_blocked_on", pid=cat.pid)
        # cat queues behind the stuck request (SEND), or is being served (REPLY)
        self.assertIn(chain["chain"][0]["state"], ("SEND", "REPLY"))
        self.assertEqual(chain["chain"][0]["waiting_for_pid"], srv.pid)
        self.assertIn(str(srv.pid), chain["explanation"][0])

    def test_send_to_named_service(self):
        code = ("import qnxpy\n"
                "with qnxpy.Channel('mcp-echo') as ch:\n"
                "    for m in ch:\n"
                "        if isinstance(m, qnxpy.Message): m.reply(m.data.upper())\n")
        srv = subprocess.Popen([sys.executable, "-c", code], env=dict(os.environ, PYTHONPATH=HERE))
        self.addCleanup(lambda: (srv.kill(), srv.wait(5)))
        for _ in range(100):
            try:
                qnxpy_open = __import__("qnxpy").open("mcp-echo")
                qnxpy_open.close()
                break
            except OSError:
                time.sleep(0.05)
        _, r = self.c.call("qnx_send", name="mcp-echo", data="hello qnx")
        self.assertEqual(r["reply_text"], "HELLO QNX")


if __name__ == "__main__":
    unittest.main(verbosity=2)
