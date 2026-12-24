import logging
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from chargewarden import control, limit_daemon
from chargewarden.limit_daemon import LimitDaemon
from chargewarden.policy import Limits
from chargewarden.power import AllBatteries
from fake_drivers import LG, TYPES, Dell, FakeSysfs, MaxOnly, ThinkPad


class LimitCase(unittest.TestCase):
    def setUp(self):
        self.logs = self.enterContext(self.assertLogs("chargewarden"))
        logging.getLogger("chargewarden").info("start")
        self.slept = 0.0
        self.conflicts = []

    def make(self, level=78, config="", **drivers):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.config_path = self.dir / "config.toml"
        if config:
            self.config_path.write_text(config)
        self.backend = FakeSysfs(self.dir, **drivers)
        for name in drivers:
            self.power(name, type="Battery", capacity=level, status="Not charging",
                       energy_full=50)
        self.power("AC", type="Mains", online=1)
        self.start()
        self.daemon.check()
        return self.daemon

    def start(self):
        self.daemon = LimitDaemon(
            self.backend, AllBatteries(self.dir / "power"), self.config_path,
            suspended=lambda: self.slept, find_conflicts=lambda: self.conflicts,
            is_tested=lambda: False,
        )

    def power(self, name, **files):
        (self.dir / "power" / name).mkdir(exist_ok=True)
        for key, value in files.items():
            (self.dir / "power" / name / key).write_text(f"{value}\n")

    def writes(self, driver):
        """What the next check writes."""
        driver.writes.clear()
        self.daemon.check()
        return driver.writes


class CheckTest(LimitCase):
    def test_writes_once_and_then_only_checks(self):
        driver = ThinkPad()
        self.make(BAT0=driver)
        self.assertEqual(driver.charges_to, 80)
        self.assertEqual(self.writes(driver), [])
        self.power("BAT0", capacity=60, status="Charging")  # the laptop does the rest
        self.power("AC", online=0)
        self.assertEqual(self.writes(driver), [])

    def test_rounded_values_are_not_written_again(self):
        for driver in (LG(), Dell()):
            self.make(config="min = 45\nmax = 52", BAT0=driver)
            self.assertEqual(self.writes(driver), [])

    def test_values_that_something_else_changed(self):
        driver = ThinkPad()
        self.make(BAT0=driver)
        driver.values.update(ThinkPad(40, 100).values)
        self.assertNotEqual(self.writes(driver), [])
        self.assertEqual(driver.charges_to, 80)

    def test_charge_type_that_something_else_changed(self):
        driver = Dell()
        self.make(BAT0=driver)
        driver.values[TYPES] = "Fast"
        self.daemon.check()
        self.assertEqual(driver.charges_to, 80)
        self.daemon.set_enabled(False)
        self.daemon.check()
        self.assertEqual(driver.values[TYPES], "Standard")  # the first one

    def test_a_fight_with_another_program_ends(self):
        driver = ThinkPad()
        self.make(BAT0=driver)
        for _ in range(30):
            driver.values.update(ThinkPad(0, 100).values)
            self.daemon.check()
        self.assertIn("does not stay", self.daemon.status()["error"])
        self.assertLessEqual(len(driver.writes), 2 * 12)
        self.daemon._repeats = 0  # the next regular check
        self.daemon.check()
        self.assertEqual(driver.charges_to, 80)
        self.assertIsNone(self.daemon.status()["error"])

    def test_unreadable_values_are_written_once_and_after_sleep(self):
        driver = MaxOnly()
        driver.unreadable = True
        self.make(BAT0=driver)
        self.assertEqual(driver.charges_to, 80)
        self.assertIsNone(self.daemon.status()["cap"]["max"])
        self.assertIsNone(self.daemon.status()["error"])
        self.assertEqual(self.writes(driver), [])
        self.slept = 100.0
        self.assertEqual(len(self.writes(driver)), 1)
        driver.unreadable = False  # readable again and right
        self.assertEqual(self.writes(driver), [])

    def test_errors_are_shown_and_tried_again(self):
        driver = ThinkPad()
        driver.broken = True
        self.make(BAT0=driver)
        self.assertIn("BAT0", self.daemon.status()["error"])
        driver.broken = False
        self.daemon.check()
        self.assertIsNone(self.daemon.status()["error"])
        self.assertEqual(driver.charges_to, 80)

    def test_unreadable_battery_level_lifts_the_limit(self):
        driver = ThinkPad()
        self.make(BAT0=driver)
        self.power("BAT0", capacity="junk")
        self.daemon.check()
        self.assertEqual(driver.charges_to, 100)
        self.assertEqual(self.daemon.status()["charging"], "allowed")

    def test_two_batteries(self):
        broken, good = ThinkPad(), LG()
        broken.broken = True
        self.make(config="min = 55\nmax = 60", BAT0=broken, BAT1=good)
        self.assertEqual(good.charges_to, 80)  # in spite of the first one
        self.assertIsNone(self.daemon.status()["cap"])
        broken.broken = False
        self.power("BAT1", capacity=40)
        self.daemon.check()
        status = self.daemon.status()
        self.assertEqual((status["cap"]["min"], status["cap"]["max"]), (55, 80))
        self.assertEqual(status["cap"]["batteries"], [
            {"name": "BAT0", "level": 78, "min": 55, "max": 60},
            {"name": "BAT1", "level": 40, "min": None, "max": 80},
        ])
        self.assertEqual((status["level"], status["has_min"]), (59, False))

    def test_a_battery_that_is_put_in_later(self):
        second = ThinkPad()
        self.make(BAT0=ThinkPad(), BAT1=second)
        (self.dir / "power/BAT1").rename(self.dir / "BAT1")
        self.daemon.check()
        second.values.update(ThinkPad().values)
        (self.dir / "BAT1").rename(self.dir / "power/BAT1")
        self.daemon.check()
        self.assertEqual(second.charges_to, 80)


class ChangeTest(LimitCase):
    def test_off_restores_and_stays_out_of_the_way(self):
        driver = Dell(active="Adaptive")
        self.make(BAT0=driver)
        self.daemon.set_enabled(False)
        self.assertEqual(driver.charges_to, 80)  # the client gets its answer first
        self.daemon.check()
        self.assertEqual((driver.charges_to, driver.values[TYPES]), (100, "Adaptive"))
        self.assertIsNone(self.daemon.status()["cap"])
        driver.values.update(Dell(50, 60, "Custom").values)  # set by another program
        self.assertEqual(self.writes(driver), [])
        self.daemon.set_enabled(True)
        self.daemon.check()
        self.assertEqual(driver.charges_to, 80)

    def test_off_is_remembered_and_writes_nothing_at_the_next_start(self):
        driver = Dell()
        self.make(BAT0=driver, config="enabled = false")
        self.assertEqual(driver.writes, [])

    def test_full_charge(self):
        for driver in (ThinkPad(), Dell(), LG()):
            self.make(BAT0=driver)
            self.daemon.start_full()
            self.daemon.check()
            self.assertEqual(driver.charges_to, 100)
            self.power("BAT0", capacity=100, status="Full")
            self.daemon.check()
            self.assertFalse(self.daemon.full)
            self.assertEqual(driver.charges_to, 80)

    def test_status_is_unknown_until_it_is_written(self):
        self.make(BAT0=LG())
        self.daemon.set_limits(Limits(55, 60))
        self.assertIsNone(self.daemon.status()["cap"])
        self.daemon.check()
        self.assertEqual(self.daemon.status()["cap"]["max"], 80)

    def test_warnings_and_model(self):
        self.conflicts = ["tlp"]
        status = self.make(BAT0=LG()).status()
        self.assertEqual(status["warnings"], ["tlp"])
        self.assertFalse(status["tested"])


class StopTest(LimitCase):
    def after_stop(self, driver, result="success", update=False, shutdown=False):
        self.make(BAT0=driver)
        marker = self.dir / "marker"
        if update:
            marker.touch()
        self.assertTrue(limit_daemon.after_stop(
            self.backend, result, marker, lambda: shutdown))
        return driver.charges_to

    def test_only_a_stop_by_hand_removes_the_limit(self):
        self.assertEqual(self.after_stop(ThinkPad()), 100)
        for result in ("signal", "exit-code", "core-dump", "watchdog", "timeout"):
            self.assertEqual(self.after_stop(ThinkPad(), result), 80, result)
        self.assertEqual(self.after_stop(ThinkPad(), update=True), 80)
        self.assertEqual(self.after_stop(ThinkPad(), shutdown=True), 80)

    def test_charge_type(self):
        driver = Dell(active="Fast")
        self.assertEqual(self.after_stop(driver, shutdown=True), 80)
        self.start()  # the next boot
        self.daemon.check()
        self.assertTrue(limit_daemon.after_stop(
            self.backend, "success", self.dir / "marker", lambda: False))
        self.assertEqual(driver.values[TYPES], "Fast")

    def test_remove_tries_again_and_reports_failure(self):
        driver = ThinkPad()
        self.make(BAT0=driver)
        driver.broken = True
        with mock.patch("time.sleep"):
            self.assertFalse(limit_daemon.remove_limits(self.backend))

        def repair(_):
            driver.broken = False

        with mock.patch("time.sleep", side_effect=repair):
            self.assertTrue(limit_daemon.remove_limits(self.backend))
        self.assertEqual(driver.charges_to, 100)

    def test_is_shutting_down(self):
        for answer, expected in (("running\n", False), ("degraded\n", False),
                                 ("stopping\n", True), ("", True)):
            with mock.patch("subprocess.run") as run:
                run.return_value.stdout = answer
                self.assertEqual(limit_daemon.is_shutting_down(), expected)
        with mock.patch("subprocess.run", side_effect=FileNotFoundError):
            self.assertTrue(limit_daemon.is_shutting_down())


SERVICE_SCRIPT = """
import sys
from pathlib import Path
from chargewarden.backends.sysfs import SysfsBackend
from chargewarden.daemon import serve
from chargewarden.limit_daemon import LimitDaemon
from chargewarden.power import AllBatteries
root = Path(sys.argv[1])
backend = SysfsBackend(root / "power", root / "state/types")
service = LimitDaemon(backend, AllBatteries(root / "power"), root / "config.toml")
sys.exit(serve(service, backend.name, root / "sock", None))
"""


class ProcessTest(unittest.TestCase):
    def test_signals(self):
        """Ctrl+C removes the limit. After SIGTERM, --after-stop decides."""
        for number, left in ((signal.SIGTERM, "80"), (signal.SIGINT, "100")):
            with self.subTest(number), tempfile.TemporaryDirectory() as tmp:
                battery = Path(tmp) / "power/BAT0"
                battery.mkdir(parents=True)
                for key, value in {"type": "Battery", "capacity": "90",
                                   "charge_control_end_threshold": "100"}.items():
                    (battery / key).write_text(value)
                process = subprocess.Popen(
                    [sys.executable, "-c", SERVICE_SCRIPT, tmp],
                    env=os.environ | {"PYTHONPATH": os.pathsep.join(sys.path)},
                    stderr=subprocess.DEVNULL,
                )
                self.addCleanup(process.kill)
                deadline = time.monotonic() + 10
                status = None
                while status is None and time.monotonic() < deadline:
                    try:
                        status = control.request("status", Path(tmp) / "sock")
                    except control.ControlError:
                        time.sleep(0.05)
                self.assertEqual(status["cap"]["max"], 80)
                process.send_signal(number)
                self.assertEqual(process.wait(timeout=10), 0)
                self.assertEqual(
                    (battery / "charge_control_end_threshold").read_text(), left)


if __name__ == "__main__":
    unittest.main()
