import tempfile
import unittest
from pathlib import Path

from chargewarden.power import AllBatteries, PowerReading, PowerSupply


class PowerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def add(self, name, **files):
        (self.root / name).mkdir(exist_ok=True)
        for key, value in files.items():
            (self.root / name / key).write_text(f"{value}\n")

    def read(self):
        return PowerSupply(self.root).read()

    def test_charger_and_battery(self):
        self.add("BAT0", type="Battery", capacity=78, status="Not charging")
        self.add("ACAD", type="Mains", online=1)
        self.assertEqual(self.read(), PowerReading(78, True, "Not charging"))
        self.add("ACAD", online=0)
        self.assertEqual(self.read(), PowerReading(78, False, "Not charging"))

    def test_mouse_battery_is_ignored(self):
        self.add("A_mouse", type="Battery", scope="Device", capacity=5, online=1)
        self.add("BAT0", type="Battery", capacity=78, status="Discharging")
        self.assertEqual(self.read(), PowerReading(78, False, "Discharging"))

    def test_without_charger_files_the_battery_status_decides(self):
        self.add("BAT0", type="Battery", capacity=78, status="Charging")
        self.assertTrue(self.read().on_ac)
        self.add("BAT0", status="Discharging")
        self.assertFalse(self.read().on_ac)

    def test_two_batteries(self):
        both = AllBatteries(self.root)
        self.assertEqual(both.read(), PowerReading(None, True, None))
        self.add("BAT0", type="Battery", capacity=100, status="Full", energy_full=20)
        self.assertEqual(both.read(), PowerReading(100, True, "Full"))
        self.add("BAT1", type="Battery", capacity=50, status="Discharging",
                 energy_full=80)
        self.add("mouse", type="Battery", scope="Device", capacity=5)
        self.assertEqual(both.read(), PowerReading(60, False, "Discharging"))
        self.assertEqual(self.read().level, 100)  # the HP backend: only the first
        self.add("BAT1", capacity=99, status="Charging", energy_full="junk")
        self.assertEqual(both.read(), PowerReading(99, True, "Charging"))
        self.assertEqual(both.levels(), {"BAT0": 100, "BAT1": 99})
        self.add("BAT1", present=0)
        self.assertEqual(both.read().level, 100)

    def test_unreadable_level(self):
        self.add("ACAD", type="Mains", online=1)
        self.assertIsNone(self.read().level)
        self.add("BAT0", type="Battery", capacity="junk")
        self.assertIsNone(self.read().level)
        self.assertIsNone(PowerSupply(self.root / "missing").read().level)
