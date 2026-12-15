"""Hardware-in-the-loop style test: the C thermostat binary is tested
against a *mock* sensor and a *mock* heater relay written in Python.
No hardware, no changes to the C program.

    python3 -m unittest -v test_thermostat
"""
import errno, os, struct, subprocess, unittest
from qnxmock import MockDevice

HERE = os.path.dirname(os.path.abspath(__file__))
THERMOSTAT = os.path.join(HERE, "thermostat")
# Same value as the C macro __DIOT(_DCMD_MISC, 0x42, int)
DCMD_HEATER_SET = 0x80000000 | (4 << 16) | (0x05 << 8) | 0x42   # _DCMD_MISC = 0x05


class ThermostatTest(unittest.TestCase):
    def setUp(self):
        self.sensor = MockDevice("/dev/mock-sensor", read="20.0\n")
        self.heater = MockDevice("/dev/mock-heater")
        self.heater.devctl[DCMD_HEATER_SET] = None          # accept the command, reply with no data
        self.addCleanup(self.sensor.close)
        self.addCleanup(self.heater.close)

    def run_thermostat(self, rc=0, binary=THERMOSTAT):
        r = subprocess.run([binary, self.sensor.path, self.heater.path],
                           capture_output=True, text=True, timeout=5)
        if rc is not None:
            self.assertEqual(r.returncode, rc, r.stderr)
        return r

    def heater_commands(self):
        return [struct.unpack("i", d)[0] for c, d in self.heater.devctls if c == DCMD_HEATER_SET]

    def test_cold_turns_heat_on(self):
        self.sensor.read = "15.2\n"
        self.assertEqual(self.run_thermostat().stdout.strip(), "15.2 HEAT_ON")
        self.assertEqual(self.heater_commands(), [1])

    def test_hot_turns_heat_off(self):
        self.sensor.read = "23.9\n"
        self.assertEqual(self.run_thermostat().stdout.strip(), "23.9 HEAT_OFF")
        self.assertEqual(self.heater_commands(), [0])

    def test_comfortable_holds(self):
        self.assertEqual(self.run_thermostat().stdout.strip(), "20.0 HOLD")
        self.assertEqual(self.heater_commands(), [])

    def test_sensor_failure_is_reported(self):
        self.sensor.fail = errno.EIO
        r = self.run_thermostat(rc=3)
        self.assertIn("Input/output error", r.stderr)

    def test_heater_failure_is_reported(self):
        self.sensor.read = "10.0\n"
        self.heater.fail = errno.EBUSY
        r = self.run_thermostat(rc=4)
        self.assertIn("heater:", r.stderr)

    # Regression tests for the fail-unsafe parse in thermostat_v1 (see thermostat.c).
    def test_garbage_reading_is_fail_safe(self):
        for reading in ("ERR\n", "\n", "nan\n", "inf\n", "21.5C\n", "999\n", "20\0junk\n", "2" * 40):
            with self.subTest(reading=reading):
                self.heater.devctls.clear()
                self.sensor.read = reading
                r = self.run_thermostat(rc=5)
                self.assertEqual(r.stdout.strip(), "FAULT HEAT_OFF")
                self.assertIn("sensor fault", r.stderr)
                self.assertEqual(self.heater_commands(), [0])

    def test_v1_turned_the_heater_on_for_garbage(self):
        self.sensor.read = "ERR\n"
        r = self.run_thermostat(binary=THERMOSTAT + "_v1")
        self.assertEqual(r.stdout.strip(), "0.0 HEAT_ON")
        self.assertEqual(self.heater_commands(), [1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
