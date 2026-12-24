import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from chargewarden import control, daemon
from chargewarden.daemon import Daemon
from chargewarden.policy import ChargeMode, Limits
from fakes import FakeBackend, FakeCallFile, FakePower

ALLOWED, STOPPED = ChargeMode.ALLOWED, ChargeMode.STOPPED


class DaemonTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.config_path = self.dir / "config.toml"
        self.power = FakePower(level=78)
        self.backend = FakeBackend()
        self.slept = 0.0
        self.daemon = Daemon(
            self.backend, self.power, self.config_path, suspended=lambda: self.slept
        )
        self.enterContext(self.assertLogs())  # keeps test output clean
        daemon.log.info("start")

    def check(self, level=None, **power):
        if level is not None:
            self.power.level = level
        for name, value in power.items():
            setattr(self.power, name, value)
        self.backend.applied.clear()
        self.daemon.check()
        return self.backend.applied


class CheckTest(DaemonTestCase):
    def test_cycle_applies_only_changes(self):
        self.assertEqual(self.check(74), [ALLOWED])
        self.assertEqual(self.check(78), [])
        self.assertEqual(self.check(80), [STOPPED])
        self.assertEqual(self.check(78), [])
        self.assertEqual(self.check(75), [ALLOWED])

    def test_start_between_limits_uses_the_reported_mode(self):
        for mode in (ALLOWED, STOPPED):
            with self.subTest(mode=mode):
                self.setUp()
                self.backend.mode = mode
                self.assertEqual(self.check(78), [mode])

    def test_on_battery_nothing_is_sent(self):
        self.assertEqual(self.check(90, on_ac=False), [])

    def test_unreadable_level_allows_charging(self):
        self.check(80)
        self.power.level = None
        self.assertEqual(self.check(), [ALLOWED])

    def test_applied_again_after_reconnect(self):
        self.check(80)
        self.assertEqual(self.check(79, on_ac=False), [])
        self.assertEqual(self.check(79, on_ac=True), [STOPPED])

    def test_applied_again_after_resume(self):
        self.check(80)
        self.slept += 600
        self.assertEqual(self.check(80), [STOPPED])
        self.assertEqual(self.check(80), [])

    def test_applied_again_when_the_firmware_changed_it(self):
        self.check(80)
        self.backend.mode = ALLOWED
        self.assertEqual(self.check(79), [STOPPED])

    def test_unclear_mode_is_not_acted_on(self):
        self.check(80)
        self.backend.mode = None
        self.assertEqual(self.check(80), [])

    def test_retries_until_the_hardware_works(self):
        self.backend.broken = True
        self.check(80)
        self.check(80)
        self.backend.broken = False
        self.assertEqual(self.check(80), [STOPPED])

    def test_lasting_error_is_logged_once(self):
        self.backend.broken = True
        with self.assertLogs(level="ERROR") as logs:
            self.check(80)
            self.check(80)
        self.assertEqual(len(logs.output), 1)


class ChangeLimitsTest(DaemonTestCase):
    def setUp(self):
        super().setUp()
        self.check(80)
        self.assertIs(self.backend.mode, STOPPED)
        self.backend.applied.clear()

    def test_below_the_new_max_charges_right_away(self):
        self.daemon.set_limits(Limits(75, 90))
        self.assertEqual(self.backend.applied, [ALLOWED])

    def test_keep_still_applies_afterwards(self):
        self.daemon.set_limits(Limits(75, 90))
        self.assertEqual(self.check(89), [])
        self.assertEqual(self.check(90), [STOPPED])
        self.assertEqual(self.check(80), [])
        self.assertEqual(self.check(75), [ALLOWED])

    def test_at_or_above_the_new_max_stays_stopped(self):
        for limits in (Limits(70, 80), Limits(60, 70)):
            with self.subTest(limits=limits):
                self.daemon.set_limits(limits)
                self.assertIs(self.backend.mode, STOPPED)
                self.assertEqual(self.backend.applied, [])

    def test_same_limits_change_nothing(self):
        self.check(78)
        self.daemon.set_limits(Limits(75, 80))
        self.assertEqual(self.backend.applied, [])

    def test_on_battery_it_takes_effect_when_the_charger_is_connected(self):
        self.check(79, on_ac=False)
        self.daemon.set_limits(Limits(75, 90))
        self.assertEqual(self.backend.applied, [])
        self.assertEqual(self.check(79, on_ac=True), [ALLOWED])

    def test_on_battery_above_the_new_max_keeps_the_earlier_stop(self):
        self.check(79, on_ac=False)
        self.daemon.set_limits(Limits(60, 70))
        self.assertEqual(self.check(65, on_ac=True), [STOPPED])

    def test_reset_follows_the_same_rule(self):
        self.daemon.set_limits(Limits(50, 60))
        self.check(78)
        self.daemon.reset()
        self.assertIs(self.backend.mode, ALLOWED)


class FullTest(DaemonTestCase):
    def test_one_charge_to_100_then_back_to_the_limits(self):
        self.check(80)
        self.daemon.full = True
        self.assertEqual(self.check(80), [ALLOWED])
        self.assertEqual(self.check(99), [])
        self.assertEqual(self.check(100), [STOPPED])
        self.assertFalse(self.daemon.full)
        self.assertEqual(self.check(90), [])

    def test_survives_unplugging(self):
        self.daemon.full = True
        self.check(90)
        self.check(85, on_ac=False)
        self.check(85, on_ac=True)
        self.assertIs(self.backend.mode, ALLOWED)


class StopTest(DaemonTestCase):
    def setUp(self):
        super().setUp()
        self.stop_fd, self.write_fd = os.pipe()
        self.addCleanup(os.close, self.stop_fd)
        self.addCleanup(os.close, self.write_fd)
        self.listener = control.listen(self.dir / "sock")
        self.addCleanup(self.listener.close)

    def test_stopping_allows_charging(self):
        self.power.level = 90
        os.write(self.write_fd, b"x")
        self.daemon.run(self.stop_fd, self.listener)
        self.assertEqual(self.backend.applied, [STOPPED, ALLOWED])

    def test_crash_allows_charging(self):
        self.backend.mode = STOPPED
        with mock.patch.object(self.power, "read", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.daemon.run(self.stop_fd, self.listener)
        self.assertEqual(self.backend.applied, [ALLOWED])

    def test_release_tries_again(self):
        self.backend.broken = True

        def repair(_):
            self.backend.broken = False

        with mock.patch("time.sleep", side_effect=repair):
            self.assertTrue(daemon.release(self.backend))
        self.assertEqual(self.backend.applied, [ALLOWED])


class LoadLimitsTest(DaemonTestCase):
    def test_broken_config_falls_back_to_defaults(self):
        self.config_path.write_text("min = 200")
        limits, error = daemon.load_limits(self.config_path)
        self.assertEqual(limits, Limits())
        self.assertIn("200", error)


SERVICE_SCRIPT = """
import sys
from pathlib import Path
from chargewarden.backends.hp_acpi import HpAcpiBackend
from chargewarden.daemon import serve
from chargewarden.power import PowerSupply
root = Path(sys.argv[1])
backend = HpAcpiBackend(root / "call", root / "board", root / "lock")
sys.exit(serve(backend, PowerSupply(root / "power"), root / "config.toml",
               root / "sock"))
"""


class ProcessTest(unittest.TestCase):
    def test_sigterm_ends_the_real_service_loop_with_charging_allowed(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "board").write_text("8BA5\n")
        for name, files in {
            "BAT0": {"type": "Battery", "capacity": "90", "status": "Charging"},
            "ACAD": {"type": "Mains", "online": "1"},
        }.items():
            (root / "power" / name).mkdir(parents=True)
            for key, value in files.items():
                (root / "power" / name / key).write_text(value)
        ok = b"[0x0, 0x0, {0x00, 0x00, 0x00, 0x00}]\0"
        read = r"\_SB.WMID.GBCO"
        allow = r"\_SB.WMID.SBCO 0 0 0 0"
        stop = r"\_SB.WMID.SBCO 0 5 0 0"
        charging = b"[0x0, 0x4, {0x01, 0xff, 0x00, 0x00}]\0"
        fake = FakeCallFile(root / "call", {read: charging, allow: ok, stop: ok})
        self.addCleanup(fake.close)

        process = subprocess.Popen(
            [sys.executable, "-c", SERVICE_SCRIPT, str(root)],
            env=os.environ | {"PYTHONPATH": os.pathsep.join(sys.path)},
            stderr=subprocess.PIPE,
        )
        self.addCleanup(process.stderr.close)
        self.addCleanup(process.kill)
        deadline = time.monotonic() + 10
        while stop not in fake.calls and time.monotonic() < deadline:
            time.sleep(0.01)
        status = control.request("status", root / "sock")
        self.assertEqual((status["level"], status["charging"]), (90, "stopped"))
        process.send_signal(signal.SIGTERM)
        self.assertEqual(process.wait(timeout=10), 0)
        self.assertEqual(fake.calls, [read, stop, allow])


class UnitFileTest(unittest.TestCase):
    unit = Path(__file__).parents[1] / "packaging" / "chargewarden.service"

    def test_stop_always_releases_and_the_call_file_stays_writable(self):
        lines = self.unit.read_text().splitlines()
        self.assertIn(
            "ExecStopPost=/usr/bin/python3 -m chargewarden.daemon --release", lines
        )
        self.assertIn(f"RestartPreventExitStatus={daemon.EXIT_UNSUPPORTED}", lines)
        for line in lines:
            self.assertFalse(line.startswith(("ProtectKernelTunables", "ProcSubset")))
