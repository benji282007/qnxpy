"""Hardware-in-the-loop style test: the C thermostat binary is tested
against a *mock* /dev/sensor written in Python. No hardware, no C changes.

    python3 -m unittest -v test_thermostat
"""
import errno, os, subprocess, threading, unittest
import qnxpy

DEV = "/dev/mock-sensor"
HERE = os.path.dirname(os.path.abspath(__file__))
THERMOSTAT = os.path.join(HERE, "thermostat")


class MockSensor:
    """Serve whatever reading the test sets; None simulates a failed sensor."""
    def __init__(self, path):
        self.reading = "20.0"
        self.rm = qnxpy.ResMgr(path)
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        for req in self.rm:
            if self.reading is None:
                req.error(errno.EIO)
            else:
                req.reply(self.reading + "\n")


class ThermostatTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sensor = MockSensor(DEV)

    def run_thermostat(self):
        return subprocess.run([THERMOSTAT, DEV], capture_output=True, text=True, timeout=5)

    def test_cold_turns_heat_on(self):
        self.sensor.reading = "15.2"
        self.assertEqual(self.run_thermostat().stdout.strip(), "15.2 HEAT_ON")

    def test_hot_turns_heat_off(self):
        self.sensor.reading = "23.9"
        self.assertEqual(self.run_thermostat().stdout.strip(), "23.9 HEAT_OFF")

    def test_comfortable_holds(self):
        self.sensor.reading = "20.0"
        self.assertEqual(self.run_thermostat().stdout.strip(), "20.0 HOLD")

    def test_sensor_failure_is_reported(self):
        self.sensor.reading = None
        r = self.run_thermostat()
        self.assertEqual(r.returncode, 3)
        self.assertIn("Input/output error", r.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
