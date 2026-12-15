"""qnxmock - mock a QNX device in a few lines, for hardware-in-the-loop tests.

    from qnxmock import MockDevice

    with MockDevice("/dev/mock-sensor", read="20.0\\n") as sensor:
        sensor.read = "15.2\\n"           # what read() returns (str, bytes or callable(req))
        sensor.fail = errno.EIO           # every request fails with this errno (None: off)
        sensor.delay = 0.25               # answer late: seconds, or callable(req) (timing faults)
    MockDevice("/dev/mock-can", stream=True)   # each read() gets one whole message (frames)
        sensor.devctl[DCMD] = handler     # handler(data: bytes) -> bytes | (ret, bytes) | None
        ...run the C program under test...
        sensor.writes                     # list of bytes the program wrote
        sensor.devctls                    # list of (dcmd, bytes) the program sent

The device lives in a background thread; it is removed again when the
`with` block ends (or the process dies). CPython only.
"""
import threading
import time

import qnxpy

__all__ = ["MockDevice"]


class MockDevice:
    def __init__(self, path, read="", mode=0o666, stream=False):
        self.path = path
        self.stream = stream                # True: every read() gets `read` whole (frames, not a file)
        self.read = read
        self.fail = None
        self.delay = None
        self.devctl = {}
        self.writes = []
        self.devctls = []
        self.handler_errors = []
        self._rm = qnxpy.ResMgr(path, mode, devctl=True)
        self._stop = False
        self._error = None
        self._t = threading.Thread(target=self._serve, name="MockDevice " + path, daemon=True)
        self._t.start()

    # -- serving ---------------------------------------------------------
    def _serve(self):
        try:
            while not self._stop:
                req = self._rm.wait(0.1)
                if req is not None:
                    try:
                        self._handle(req)
                    except Exception as e:  # a bad handler must not kill the device
                        self.handler_errors.append(e)
                        del self.handler_errors[:-50]
                        try:
                            if req.pending:
                                req.error(5)    # EIO
                        except Exception:
                            pass
        except BaseException as e:          # surfaced by close()
            self._error = e

    @property
    def alive(self):
        return self._t is not None and self._t.is_alive()

    def _handle(self, req):
        d = self.delay(req) if callable(self.delay) else self.delay
        if d:
            # The client stays REPLY-blocked meanwhile, exactly as with a slow
            # driver; a client-side timeout is honoured when we answer.
            time.sleep(d)
        if self.fail is not None:
            req.error(self.fail)
        elif req.kind == "read":
            content = self.read(req) if callable(self.read) else self.read
            if self.stream:
                req.reply_stream(content)
            else:
                req.reply(content)
        elif req.kind == "write":
            self.writes.append(req.data)
            req.reply()
        elif req.kind == "devctl":
            self.devctls.append((req.dcmd, req.data))
            if req.dcmd not in self.devctl:
                req.error(25)               # ENOTTY: "Inappropriate I/O control operation"
                return
            h = self.devctl[req.dcmd]
            out = h(req.data) if callable(h) else h
            if out is None:
                req.reply()
            elif isinstance(out, tuple):
                req.reply(out[1], ret=out[0])
            else:
                req.reply(out)

    # -- lifecycle -------------------------------------------------------
    def close(self):
        if self._t is None:
            return
        self._stop = True
        self._t.join()
        self._t = None
        self._rm.close()
        if self._error is not None:
            raise self._error

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False
