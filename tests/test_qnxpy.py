"""On-target tests for qnxpy. Run on QNX:  python3 -m unittest -v test_qnxpy

Uses only the standard library (pytest is not part of the QNX image).
ResMgr tests need root (PROCMGR_AID_PATHSPACE).
"""
import errno
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import unittest

import qnxpy

HERE = os.path.dirname(os.path.abspath(__file__))
QNXMSG = shutil.which("qnxmsg") or os.path.join(HERE, "qnxmsg")


def serve(fn):
    t = threading.Thread(target=fn, daemon=True)
    t.start()
    return t


class MessagePassing(unittest.TestCase):
    def setUp(self):
        self.ch = qnxpy.Channel()
        self.conn = qnxpy.connect(os.getpid(), self.ch.chid)

    def tearDown(self):
        self.conn.close()
        self.ch.close()

    def test_send_receive_reply(self):
        def srv():
            m = self.ch.receive()
            self.assertEqual(m.pid, os.getpid())
            m.reply(m.data[::-1])
        t = serve(srv)
        self.assertEqual(self.conn.send(b"abc"), b"cba")
        t.join()

    def test_reply_status_truncates(self):
        def srv():
            self.ch.receive().reply(b"hello world", status=5)
        serve(srv)
        self.assertEqual(self.conn.send(b"x"), b"hello")

    def test_error_reply_raises_errno(self):
        serve(lambda: self.ch.receive().error(errno.EBUSY))
        with self.assertRaises(OSError) as cm:
            self.conn.send(b"x")
        self.assertEqual(cm.exception.errno, errno.EBUSY)

    def test_large_message_uses_msgread(self):
        payload = os.urandom(200_000)
        def srv():
            m = self.ch.receive(bufsize=1024)
            m.reply(len(m.data).to_bytes(4, "little") + m.data[-16:])
        serve(srv)
        r = self.conn.send(payload)
        self.assertEqual(int.from_bytes(r[:4], "little"), len(payload))
        self.assertEqual(r[4:], payload[-16:])

    def test_pulse(self):
        self.conn.pulse(5, 1234)
        p = self.ch.receive(timeout=2)
        self.assertIsInstance(p, qnxpy.Pulse)
        self.assertEqual((p.code, p.value), (5, 1234))

    def test_pulse_code_validated(self):
        with self.assertRaises(ValueError):
            self.conn.pulse(200)

    def test_receive_timeout(self):
        t0 = time.monotonic()
        self.assertIsNone(self.ch.receive(timeout=0.2))
        self.assertGreater(time.monotonic() - t0, 0.15)

    def test_send_timeout(self):
        # The server holds the message and keeps receiving; the client's
        # timeout reaches it as an unblock pulse and qnxpy releases the client.
        held = []
        def srv():
            while True:
                m = self.ch.receive(timeout=3)
                if m is None or not isinstance(m, qnxpy.Message):
                    break
                held.append(m)
        serve(srv)
        t0 = time.monotonic()
        with self.assertRaises(TimeoutError):
            self.conn.send(b"x", timeout=0.3)
        self.assertLess(time.monotonic() - t0, 2)
        time.sleep(0.2)
        self.assertFalse(held[0].reply(b"late"))          # sender is gone: False, no exception

    def test_reply_to_vanished_sender_returns_false(self):
        code = ("import qnxpy,sys\n"
                "c=qnxpy.connect(%d,%d)\n"
                "c.send(b'hi')\n") % (os.getpid(), self.ch.chid)
        held = []
        def srv():                               # keep receiving: the kill arrives
            while True:                          # as an unblock pulse we must see
                m = self.ch.receive(timeout=3)
                if m is None:
                    break
                if isinstance(m, qnxpy.Message):
                    held.append(m)
        serve(srv)
        p = subprocess.Popen([sys.executable, "-c", code])
        for _ in range(100):
            if held:
                break
            time.sleep(0.05)
        p.kill()
        p.wait(5)                                # the client can exit promptly
        time.sleep(0.2)
        self.assertFalse(held[0].reply(b"too late"))

    def test_payload_starting_like_io_connect_is_delivered(self):
        # 0x0100 is _IO_CONNECT; unnamed channels must not filter user data
        def srv():
            m = self.ch.receive(timeout=5)
            m.reply(m.data)
        serve(srv)
        self.assertEqual(self.conn.send(b"\x00\x01abc"), b"\x00\x01abc")

    def test_raw_send_returns_status(self):
        serve(lambda: self.ch.receive(timeout=5).reply(b"payload", status=0))
        st, data = self.conn.send(b"x", reply_size=7, raw=True)
        self.assertEqual((st, data), (0, b"payload"))

    def test_unreplied_message_gets_eio(self):
        def srv():
            m = self.ch.receive()
            del m                                           # dropped unanswered
        serve(srv)
        with self.assertRaises(OSError) as cm:
            self.conn.send(b"x")
        self.assertEqual(cm.exception.errno, errno.EIO)

    def test_double_reply_rejected(self):
        done = threading.Event()
        def srv():
            m = self.ch.receive()
            m.reply(b"ok")
            with self.assertRaises(RuntimeError):
                m.reply(b"again")
            done.set()
        serve(srv)
        self.assertEqual(self.conn.send(b"x"), b"ok")
        self.assertTrue(done.wait(2))

    def test_gil_released_while_blocked(self):
        ticks = []
        stop = threading.Event()
        def spin():
            while not stop.is_set():
                ticks.append(1)
                time.sleep(0.01)
        serve(spin)
        self.assertIsNone(self.ch.receive(timeout=0.3))
        stop.set()
        self.assertGreater(len(ticks), 5)


class NamedChannel(unittest.TestCase):
    def test_python_to_python(self):
        with qnxpy.Channel("qnxpy-test-a") as ch:
            serve(lambda: ch.receive().reply(b"pong"))
            with qnxpy.open("qnxpy-test-a") as c:
                self.assertEqual(c.send(b"ping"), b"pong")

    def test_c_client_to_python_server(self):
        with qnxpy.Channel("qnxpy-test-b") as ch:
            def srv():
                m = ch.receive()
                m.reply(b"Py:" + m.data.rstrip(b"\0") + b"\0")
            serve(srv)
            out = subprocess.run([QNXMSG, "qnxpy-test-b", "from C"],
                                 capture_output=True, text=True, timeout=10)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn("Py:from C", out.stdout)

    def test_c_pulse_to_python(self):
        with qnxpy.Channel("qnxpy-test-c") as ch:
            subprocess.run([QNXMSG, "-p", "qnxpy-test-c", "9", "77"], check=True,
                           capture_output=True, timeout=10)
            p = ch.receive(timeout=5)
            self.assertEqual((p.code, p.value), (9, 77))

    def test_open_missing_name(self):
        with self.assertRaises(OSError):
            qnxpy.open("qnxpy-does-not-exist")


@unittest.skipUnless(os.geteuid() == 0, "ResMgr needs root")
class ResourceManager(unittest.TestCase):
    path = "/dev/qnxpy-test"

    def start(self, handler, **kw):
        self.rm = qnxpy.ResMgr(self.path, **kw)
        def loop():
            for req in self.rm:
                if handler(req) is False:
                    if req.pending:
                        req.error(errno.ECANCELED)
                    break
        self.t = serve(loop)

    def tearDown(self):
        # Make the server loop exit (its handler sees self.stop on the next
        # read), detach the path, and only then close our fd: with no loop
        # left, nobody would answer the close message.
        if getattr(self, "rm", None) is not None:
            self.stop = True
            fd = os.open(self.path, os.O_RDONLY)
            try:
                os.read(fd, 1)
            except OSError:
                pass
            self.t.join(5)
            self.rm.close()
            try:
                os.close(fd)
            except OSError:
                pass

    def test_cat_sees_content_once(self):
        self.start(lambda r: r.reply("21.5\n") if not getattr(self, "stop", 0) else False)
        out = subprocess.run(["cat", self.path], capture_output=True, text=True, timeout=10)
        self.assertEqual(out.stdout, "21.5\n")

    def test_partial_reads_slice_content(self):
        self.start(lambda r: r.reply(b"abcdefgh") if not getattr(self, "stop", 0) else False)
        fd = os.open(self.path, os.O_RDONLY)
        try:
            self.assertEqual(os.read(fd, 3), b"abc")
            self.assertEqual(os.read(fd, 3), b"def")
            self.assertEqual(os.read(fd, 3), b"gh")
            self.assertEqual(os.read(fd, 3), b"")
        finally:
            os.close(fd)

    def test_write_delivers_data(self):
        got = []
        def h(r):
            if getattr(self, "stop", 0):
                return False
            if r.kind == "write":
                got.append(r.data)
                r.reply()
            else:
                r.reply(b"")
        self.start(h)
        with open(self.path, "wb", buffering=0) as f:
            self.assertEqual(f.write(b"set 42"), 6)
        self.assertEqual(got, [b"set 42"])

    def test_partial_write_ack(self):
        def h(r):
            if getattr(self, "stop", 0):
                return False
            r.reply(2) if r.kind == "write" else r.reply(b"")
        self.start(h)
        fd = os.open(self.path, os.O_WRONLY)
        try:
            self.assertEqual(os.write(fd, b"abcdef"), 2)
        finally:
            os.close(fd)

    def test_error_reaches_client(self):
        def h(r):
            if getattr(self, "stop", 0):
                return False
            r.error(errno.EBUSY)
        self.start(h)
        with self.assertRaises(OSError) as cm:
            with open(self.path, "rb") as f:
                f.read()
        self.assertEqual(cm.exception.errno, errno.EBUSY)

    def test_unanswered_request_fails_with_eio(self):
        seen = []
        def h(r):
            if getattr(self, "stop", 0):
                return False
            seen.append(r)                         # keep it, never answer
        self.start(h)
        fd = os.open(self.path, os.O_RDONLY)
        try:
            # first read stays blocked until the server waits again; a second
            # client read from another thread makes the server move on
            res = {}
            def reader():
                try:
                    os.read(fd, 10)
                except OSError as e:
                    res["errno"] = e.errno
            t = serve(reader)
            time.sleep(0.5)
            fd2 = os.open(self.path, os.O_RDONLY)  # open goes through the loop
            os.close(fd2)
            t.join(5)
            self.assertEqual(res.get("errno"), errno.EIO)
            with self.assertRaises(RuntimeError):
                seen[0].reply(b"late")             # stale request refused
        finally:
            os.close(fd)

    def test_events_and_open_count(self):
        kinds = []
        def h(r):
            if getattr(self, "stop", 0) and r.kind == "read":
                return False
            kinds.append(r.kind)
            if r.kind == "read":
                r.reply(str(self.rm.open_count))
        self.start(h, events=True)
        with open(self.path) as f:
            self.assertEqual(f.read(), "1")
        time.sleep(0.2)
        self.assertEqual(kinds[:2], ["open", "read"])
        self.assertIn("close", kinds)

    def test_mode_and_stat(self):
        self.start(lambda r: False if getattr(self, "stop", 0) else r.reply(b""), mode=0o640)
        st = os.stat(self.path)
        self.assertEqual(st.st_mode & 0o777, 0o640)

    def test_kill_9_removes_path(self):
        code = ("import qnxpy,sys\n"
                "rm=qnxpy.ResMgr('/dev/qnxpy-kill')\n"
                "print('up',flush=True)\n"
                "for r in rm: r.reply('x')\n")
        p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        self.assertEqual(p.stdout.readline().strip(), "up")
        self.assertTrue(os.path.exists("/dev/qnxpy-kill"))
        p.send_signal(signal.SIGKILL)
        p.wait(5)
        p.stdout.close()
        time.sleep(0.2)
        self.assertFalse(os.path.exists("/dev/qnxpy-kill"))

    def test_devctl(self):
        DCMD = qnxpy.DEVDIR_TOFROM | (8 << 16) | (0x0F << 8) | 0x10
        seen = []
        def h(r):
            if getattr(self, "stop", 0):
                return False
            if r.kind == "devctl":
                seen.append((r.dcmd, r.data, r.nbytes))
                if r.dcmd == DCMD:
                    r.reply(r.data[::-1], ret=7)
                else:
                    r.error(errno.ENOTTY)
            else:
                r.reply(b"")
        self.start(h, devctl=True)
        fd = os.open(self.path, os.O_RDWR)
        try:
            self.assertEqual(qnxpy.devctl(fd, DCMD, b"abcdefgh"), (7, b"hgfedcba"))
            with self.assertRaises(OSError) as cm:
                qnxpy.devctl(fd, DCMD + 1, b"x")
            self.assertEqual(cm.exception.errno, errno.ENOTTY)
            # a generic devctl is still answered by the iofunc layer, not Python
            DCMD_ALL_GETFLAGS = qnxpy.DEVDIR_FROM | (4 << 16) | 0x101
            qnxpy.devctl(fd, DCMD_ALL_GETFLAGS, size=4)
        finally:
            os.close(fd)
        self.assertEqual(seen[0], (DCMD, b"abcdefgh", 8))
        self.assertEqual(len(seen), 2)

    def test_wait_timeout(self):
        rm = qnxpy.ResMgr(self.path)
        try:
            t0 = time.monotonic()
            self.assertIsNone(rm.wait(0.2))
            self.assertLess(time.monotonic() - t0, 2)
        finally:
            rm.close()

    def test_devctl_off_by_default(self):
        self.start(lambda r: False if getattr(self, "stop", 0) else r.reply(b""))
        fd = os.open(self.path, os.O_RDWR)
        try:
            with self.assertRaises(OSError):              # iofunc default, not Python
                qnxpy.devctl(fd, qnxpy.DEVDIR_TO | (4 << 16) | 0x0F10, b"abcd")
        finally:
            os.close(fd)

    def test_zero_write_ack_rejected(self):
        errs = []
        def h(r):
            if getattr(self, "stop", 0):
                return False
            if r.kind == "write":
                try:
                    r.reply(0)
                except ValueError:
                    errs.append(1)
                    r.reply()
            else:
                r.reply(b"")
        self.start(h)
        fd = os.open(self.path, os.O_WRONLY)
        try:
            self.assertEqual(os.write(fd, b"abc"), 3)
        finally:
            os.close(fd)
        self.assertEqual(errs, [1])

    def test_close_while_waiting_is_refused(self):
        self.start(lambda r: False if getattr(self, "stop", 0) else r.reply(b""))
        time.sleep(0.2)
        with self.assertRaises(RuntimeError):
            self.rm.close()

    def test_relative_path_rejected(self):
        with self.assertRaises(ValueError):
            qnxpy.ResMgr("dev/nope")


class SensorExamples(unittest.TestCase):
    """examples/sensor.py and its C twin must refuse values that would poison the
    reading (a live MCP session found that one "nan" write broke sensor_c for good)."""

    def check(self, argv):
        if os.path.exists("/dev/sensor"):
            self.skipTest("/dev/sensor is already served by another process")
        p = subprocess.Popen(argv, cwd=HERE)
        try:
            for _ in range(100):
                if os.path.exists("/dev/sensor"):
                    break
                time.sleep(0.05)
            for bad in ("nan\n", "inf\n", "-inf\n", "1e9\n", "30abc\n", "0x1e\n", ""):
                with self.assertRaises(OSError, msg=repr(bad)) as cm:
                    fd = os.open("/dev/sensor", os.O_WRONLY)
                    try:
                        os.write(fd, bad.encode())
                    finally:
                        os.close(fd)
                self.assertEqual(cm.exception.errno, errno.EINVAL, repr(bad))
            with open("/dev/sensor", "w") as f:
                f.write(" 30\r\n")         # whitespace around a number is fine in both
            with open("/dev/sensor") as f:
                self.assertEqual(f.read(), "25.75\n")
        finally:
            p.kill()
            p.wait(5)
        time.sleep(0.2)
        self.assertFalse(os.path.exists("/dev/sensor"), "kill -9 must remove the path")

    def test_sensor_py(self):
        self.check([sys.executable, os.path.join(HERE, "sensor.py")])

    @unittest.skipUnless(os.path.exists(os.path.join(HERE, "sensor_c")), "sensor_c not built")
    def test_sensor_c(self):
        self.check([os.path.join(HERE, "sensor_c")])


if __name__ == "__main__":
    unittest.main(verbosity=2)
