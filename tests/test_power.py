import tempfile
import unittest
from pathlib import Path

from chargewarden.power import PowerReading, PowerSupply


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

    def test_unreadable_level(self):
        self.add("ACAD", type="Mains", online=1)
        self.assertIsNone(self.read().level)
        self.add("BAT0", type="Battery", capacity="junk")
        self.assertIsNone(self.read().level)
        self.assertIsNone(PowerSupply(self.root / "missing").read().level)
