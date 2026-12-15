"""Interop tests for MicroPython + qnx module, driven from CPython on QNX.

Starts MicroPython servers as subprocesses and talks to them from CPython
(file I/O, qnxpy) and from the plain C client. Run on QNX:
    python3 -m unittest -v test_micropython
"""
import errno, os, shutil, signal, subprocess, time, unittest

import qnxpy

HERE = os.path.dirname(os.path.abspath(__file__))
MP = os.environ.get("MICROPYTHON") or os.path.join(HERE, "micropython")
QNXMSG = shutil.which("qnxmsg") or os.path.join(HERE, "qnxmsg")


def mp_server(code, ready_path=None, name=None):
    p = subprocess.Popen([MP, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if ready_path and os.path.exists(ready_path):
            return p
        if name:
            try:
                qnxpy.open(name).close()
                return p
            except OSError:
                pass
        if p.poll() is not None:
            raise RuntimeError(p.stdout.read().decode())
        time.sleep(0.05)
    p.kill()
    raise TimeoutError("server did not come up")


def stop(p):
    p.kill()
    p.wait(5)
    p.stdout.close()


@unittest.skipUnless(os.path.exists(MP), "micropython binary not found")
class MicroPythonInterop(unittest.TestCase):
    def test_platform(self):
        out = subprocess.run([MP, "-c", "import sys, qnx; print(sys.platform)"],
                             capture_output=True, text=True, timeout=10)
        self.assertEqual(out.stdout.strip(), "qnx")

    def test_sensor_example(self):
        p = subprocess.Popen([MP, os.path.join(HERE, "sensor.py")])
        try:
            for _ in range(100):
                if os.path.exists("/dev/sensor"):
                    break
                time.sleep(0.05)
            with open("/dev/sensor") as f:
                self.assertEqual(f.read(), "21.50\n")
            with open("/dev/sensor", "w") as f:
                f.write("30")
            with open("/dev/sensor") as f:
                self.assertEqual(f.read(), "25.75\n")
            with self.assertRaises(OSError) as cm:
                with open("/dev/sensor", "w") as f:
                    f.write("not a number")
            self.assertEqual(cm.exception.errno, errno.EINVAL)
        finally:
            p.kill(); p.wait(5)
        time.sleep(0.2)
        self.assertFalse(os.path.exists("/dev/sensor"), "kill -9 must remove the path")

    def test_c_client_and_pulse(self):
        p = subprocess.Popen([MP, os.path.join(HERE, "echo_server.py")],
                             stdout=subprocess.PIPE, text=True)
        try:
            self.assertIn("listening", p.stdout.readline())
            out = subprocess.run([QNXMSG, "qnxpy-demo", "hi"], capture_output=True, text=True, timeout=10)
            self.assertIn("python got: HI", out.stdout)
            subprocess.run([QNXMSG, "-p", "qnxpy-demo", "1", "0"], check=True, capture_output=True, timeout=10)
            self.assertEqual(p.wait(10), 0)
        finally:
            if p.poll() is None:
                p.kill(); p.wait(5)
            p.stdout.close()

    def test_cpython_client_to_micropython_server(self):
        code = ("import qnx\n"
                "for m in qnx.Channel('mp-t1'):\n"
                "    m.reply(bytes(reversed(m.data))) if m.data != b'err' else m.error(16)\n")
        p = mp_server(code, name="mp-t1")
        try:
            with qnxpy.open("mp-t1") as c:
                self.assertEqual(c.send(b"abc"), b"cba")
                payload = os.urandom(100_000)
                self.assertEqual(c.send(payload, reply_size=len(payload)), payload[::-1])
                with self.assertRaises(OSError) as cm:
                    c.send(b"err")
                self.assertEqual(cm.exception.errno, errno.EBUSY)
        finally:
            stop(p)

    def test_micropython_client_to_cpython_server(self):
        import threading
        with qnxpy.Channel("cp-t2") as ch:
            def srv():
                m = ch.receive(timeout=10)
                m.reply(b"cpython:" + m.data)
                ch.receive(timeout=10)          # the pulse
            t = threading.Thread(target=srv, daemon=True); t.start()
            out = subprocess.run([MP, "-c",
                "import qnx\nc=qnx.open('cp-t2')\nprint(c.send(b'mp'))\nc.pulse(4, 2)\n"],
                capture_output=True, text=True, timeout=10)
            t.join(10)
            self.assertIn("b'cpython:mp'", out.stdout, out.stderr)

    def test_send_timeout_and_raw(self):
        code = ("import qnx\n"
                "ch = qnx.Channel('mp-t4')\n"
                "while True:\n"
                "    ch.receive().reply(b'ok', 0)\n")
        p = mp_server(code, name="mp-t4")
        try:
            with qnxpy.open("mp-t4") as c:
                self.assertEqual(c.send(b"x", reply_size=2, raw=True), (0, b"ok"))
            out = subprocess.run([MP, "-c",
                "import qnx\nc=qnx.open('mp-t4')\nprint(c.send(b'q', 8, None, True))\n"],
                capture_output=True, text=True, timeout=10)
            self.assertIn("(0,", out.stdout + out.stderr)
        finally:
            stop(p)

    def test_unanswered_message_gets_eio(self):
        code = ("import qnx, gc\n"
                "ch = qnx.Channel('mp-t3')\n"
                "while True:\n"
                "    m = ch.receive()\n"
                "    m = None\n"
                "    gc.collect()\n")
        p = mp_server(code, name="mp-t3")
        try:
            with qnxpy.open("mp-t3") as c:
                with self.assertRaises(OSError) as cm:
                    c.send(b"x", timeout=5)
                self.assertEqual(cm.exception.errno, errno.EIO)
        finally:
            stop(p)


if __name__ == "__main__":
    unittest.main(verbosity=2)
