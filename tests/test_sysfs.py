import errno
import itertools
import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from chargewarden.backends.base import BackendError
from chargewarden.backends.sysfs import Cap, SysfsBackend
from chargewarden.policy import Limits
from fake_drivers import (
    END, LG, START, TYPES, Dell, Driver, FakeSysfs, MaxOnly, Msi, ThinkPad, Toshiba,
)


class SysfsCase(unittest.TestCase):
    def setUp(self):
        self.enterContext(self.assertLogs("chargewarden", "DEBUG"))
        logging.getLogger("chargewarden").info("start")

    def make(self, **drivers):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        return FakeSysfs(self.dir, **drivers)

    def saved(self):
        path = self.dir / "state/charge_types.json"
        return json.loads(path.read_text()) if path.exists() else None


class LevelsTest(SysfsCase):
    def test_every_change_ends_at_the_right_level(self):
        """From all limits to all others, in an order that each driver accepts."""
        limits = [Limits(m - 5, m) for m in (60, 65, 80, 95, 100)]
        limits += [Limits(50, 80), Limits(50, 100)]
        for kind, (before, after) in itertools.product(
            (Driver, ThinkPad, Dell, MaxOnly, Msi), itertools.product(limits, limits)
        ):
            with self.subTest(kind=kind.__name__, before=before, after=after):
                driver = kind(before.min, before.max)
                backend = self.make(BAT0=driver)
                cap = backend.set_limits("BAT0", after)
                self.assertEqual((cap.max, driver.charges_to), (after.max, after.max))
                if kind in (Driver, ThinkPad, Dell):
                    self.assertEqual(cap.min, after.min)
                backend.lift("BAT0")
                self.assertEqual(driver.charges_to, 100)

    def test_thinkpad_order(self):
        for before, first in ((Limits(75, 80), START), (Limits(40, 50), END)):
            driver = ThinkPad(before.min, before.max)
            self.make(BAT0=driver).set_limits("BAT0", Limits(55, 60))
            self.assertEqual([file for file, _ in driver.writes],
                             [first, END if first == START else START])

    def test_nothing_is_written_if_it_is_already_right(self):
        for driver in (ThinkPad(75, 80), Dell(75, 80, "Custom"), LG(high=80)):
            self.make(BAT0=driver).set_limits("BAT0", Limits(75, 80))
            self.assertEqual(driver.writes, [])

    def test_values_that_the_laptop_does_not_support(self):
        for driver, wanted, real in (
            (LG(), 60, 80), (LG(), 95, 80), (LG(), 80, 80),
            (Toshiba(), 60, 80), (Toshiba(), 95, 100),
            (Dell(), 52, 55),
        ):
            with self.subTest(driver=type(driver).__name__, wanted=wanted):
                cap = self.make(BAT0=driver).set_limits("BAT0", Limits(wanted - 5, wanted))
                self.assertEqual((cap.max, driver.charges_to), (real, real))

    def test_other_errors_do_not_choose_another_limit(self):
        driver = ThinkPad()
        driver.broken = True
        with self.assertRaisesRegex(BackendError, "BAT0: a limit of 60% can't be set"):
            self.make(BAT0=driver).set_limits("BAT0", Limits(55, 60))
        self.assertNotIn((END, "80"), driver.writes)

    def test_unreadable_values_are_written_blindly_in_the_right_order(self):
        driver = ThinkPad(75, 80)
        driver.unreadable = True
        backend = self.make(BAT0=driver)
        self.assertEqual(backend.set_limits("BAT0", Limits(55, 60)), Cap(None, None))
        self.assertEqual(driver.values, {START: 55, END: 60})

    def test_without_a_limit_the_battery_does_not_wait_until_it_is_low(self):
        for driver, low in ((ThinkPad(75, 80), 0), (Dell(75, 80, "Custom"), 95)):
            cap = self.make(BAT0=driver).lift("BAT0")
            self.assertEqual((cap.min, cap.max), (low, 100))

    def test_msi_ends_at_100_although_0_means_10_for_it(self):
        driver = Msi(70, 80)
        self.make(BAT0=driver).lift("BAT0")
        self.assertEqual(driver.charges_to, 100)


class ChargeTypeTest(SysfsCase):
    def test_old_type_is_on_disk_before_it_changes_and_restored_at_the_end(self):
        driver = Dell(active="Adaptive")
        backend = self.make(BAT0=driver)
        seen = []
        store = driver.store

        def spy(file, text):
            if file == TYPES:
                seen.append((text, self.saved()))
            store(file, text)

        driver.store = spy
        backend.set_limits("BAT0", Limits(75, 80))
        self.assertEqual(seen, [("Custom", {"BAT0": "Adaptive"})])
        # After a crash or reboot, another process still knows it.
        again = FakeSysfs.__new__(FakeSysfs)
        SysfsBackend.__init__(again, self.dir / "power", self.dir / "state/charge_types.json")
        again.drivers = {"BAT0": driver}
        again.set_limits("BAT0", Limits(55, 60))
        self.assertEqual(self.saved(), {"BAT0": "Adaptive"})
        again.remove("BAT0")
        self.assertEqual(driver.values[TYPES], "Adaptive")
        self.assertEqual(driver.charges_to, 100)
        self.assertIsNone(self.saved())

    def test_nothing_changes_if_the_old_type_cannot_be_saved(self):
        driver = Dell()
        backend = self.make(BAT0=driver)
        with (mock.patch("os.replace", side_effect=OSError(errno.ENOSPC, "disk full")),
              self.assertRaisesRegex(BackendError, "disk full")):
            backend.set_limits("BAT0", Limits(75, 80))
        self.assertEqual(driver.values[TYPES], "Standard")
        self.assertEqual(list((self.dir / "state").iterdir()), [])

    def test_a_type_that_was_custom_before_stays(self):
        driver = Dell(50, 90, "Custom")
        backend = self.make(BAT0=driver)
        backend.set_limits("BAT0", Limits(75, 80))
        backend.remove("BAT0")
        self.assertEqual((driver.values[TYPES], driver.charges_to), ("Custom", 100))

    def test_failed_restore_is_not_forgotten(self):
        driver = Dell()
        backend = self.make(BAT0=driver)
        backend.set_limits("BAT0", Limits(75, 80))
        driver.broken = True
        with self.assertRaises(BackendError):
            backend.remove("BAT0")
        self.assertEqual(self.saved(), {"BAT0": "Standard"})
        driver.broken = False
        backend.remove("BAT0")
        self.assertEqual(driver.values[TYPES], "Standard")

    def test_a_type_that_can_not_be_read_is_not_overwritten(self):
        driver = Dell()
        backend = self.make(BAT0=driver)
        driver.unreadable = True
        with self.assertRaisesRegex(BackendError, "type can't be read"):
            backend.set_limits("BAT0", Limits(75, 80))
        self.assertNotIn(TYPES, [file for file, _ in driver.writes])

    def test_types_with_two_words(self):
        backend = self.make(BAT0=Dell(active="Long Life"))
        backend.drivers["BAT0"].show = lambda _: "Standard [Long Life] Custom"
        self.assertEqual(backend._types("BAT0")[1], "Long Life")


class DetectionTest(SysfsCase):
    def test_batteries(self):
        backend = self.make(BAT0=ThinkPad(), BAT1=LG(), hid_mouse=MaxOnly())
        (self.dir / "power/hid_mouse/scope").write_text("Device\n")
        (self.dir / "power/ACAD").mkdir()
        self.assertEqual(backend.batteries(), ["BAT0", "BAT1"])
        self.assertEqual([backend.has_min(n) for n in ("BAT0", "BAT1")], [True, False])
        self.assertTrue(backend.is_supported())
        self.assertFalse(SysfsBackend(self.dir / "missing").is_supported())

    def test_plain_files(self):
        """The real file access, without a fake driver in between."""
        self.make()
        battery = self.dir / "power/BAT0"
        battery.mkdir(parents=True)
        (battery / END).write_text("100\n")
        backend = SysfsBackend(self.dir / "power", self.dir / "state/types")
        self.assertEqual(backend.set_limits("BAT0", Limits(75, 80)), Cap(None, 80))
        self.assertEqual((battery / END).read_text(), "80")
        (battery / END).unlink()
        with self.assertRaises(BackendError):  # and the file is not created
            backend.set_limits("BAT0", Limits(75, 80))
        self.assertFalse((battery / END).exists())


if __name__ == "__main__":
    unittest.main()
