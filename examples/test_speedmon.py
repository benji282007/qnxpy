"""Fault injection for a CAN-style signal monitor: the C binary `speedmon` is
tested against a mocked /dev/can device written in Python, including bus-off,
a late frame (timing fault) and implausible values. No CAN hardware.

    python3 -m unittest -v test_speedmon
"""
import errno, os, struct, subprocess, unittest
from qnxmock import MockDevice

HERE = os.path.dirname(os.path.abspath(__file__))
SPEEDMON = os.path.join(HERE, "speedmon")
DCMD_CAN_SET_BITRATE = 0x80000000 | (4 << 16) | (0x05 << 8) | 0x43   # __DIOT(_DCMD_MISC, 0x43, uint32_t)


def frame(can_id, payload):
    """struct can_frame: u32 id, u8 len, 3 pad, 8 data (SocketCAN layout)."""
    return struct.pack("<IB3x8s", can_id, len(payload), payload.ljust(8, b"\0"))


def speed(kmh):
    return frame(0x0F0, struct.pack("<H", round(kmh * 100)))


class SpeedMonitorTest(unittest.TestCase):
    def setUp(self):
        self.can = MockDevice("/dev/mock-can", stream=True)    # one frame per read()
        self.can.devctl[DCMD_CAN_SET_BITRATE] = None
        self.addCleanup(self.can.close)

    def bus(self, frames, delays=None):
        """Serve `frames` in order, one per read(); optional per-frame delay (s)."""
        q = list(frames)
        self.can.read = lambda req: q.pop(0) if q else speed(50)
        if delays:
            d = list(delays)
            self.can.delay = lambda req: (d.pop(0) if d else 0) if req.kind == "read" else 0

    def run_monitor(self, rc, n=5):
        r = subprocess.run([SPEEDMON, self.can.path, str(n)], capture_output=True, text=True, timeout=10)
        self.assertEqual(r.returncode, rc, r.stdout + r.stderr)
        return r.stdout

    def test_normal_traffic(self):
        self.bus([speed(50), frame(0x123, b"\x01"), speed(52.5), speed(55), speed(54)])
        out = self.run_monitor(0)
        self.assertIn("speed 52.50 km/h", out)
        bitrate = [struct.unpack("<I", d)[0] for c, d in self.can.devctls if c == DCMD_CAN_SET_BITRATE]
        self.assertEqual(bitrate, [500000])

    def test_late_frame_is_a_timeout_dtc(self):
        self.bus([speed(50)] * 5, delays=[0, 0, 0.3])          # third frame 300 ms late
        out = self.run_monitor(7)
        self.assertIn("speed signal timeout", out)
        self.assertIn("SAFE_STATE", out)
        # the mock's log is the evidence that the fault was really injected
        reads = [e for e in self.can.log if e["kind"] == "read"]
        self.assertEqual([e.get("delay_s") for e in reads[:3]], [None, None, 0.3])

    def test_implausible_jump_is_a_dtc(self):
        self.bus([speed(50), speed(51), speed(140)])
        self.assertIn("implausible speed", self.run_monitor(6))

    def test_out_of_range_is_a_dtc(self):
        self.bus([speed(320)])
        self.assertIn("implausible speed", self.run_monitor(6))

    def test_bus_off_is_reported(self):
        self.bus([speed(50)])
        self.can.fail = errno.EIO
        # EIO fails the bitrate devctl first: the monitor must not start
        self.run_monitor(4)

    def test_bus_off_while_running(self):
        n = [0]
        def rd(req):
            n[0] += 1
            if n[0] == 3:
                self.can.fail = errno.EIO                      # controller goes bus-off
            return speed(50)
        self.can.read = rd
        out = self.run_monitor(8)
        self.assertIn("BUS_ERROR SAFE_STATE", out)

    def test_refused_bitrate(self):
        del self.can.devctl[DCMD_CAN_SET_BITRATE]
        self.run_monitor(4)


if __name__ == "__main__":
    unittest.main(verbosity=2)
