import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from chargewarden import config, control, daemon
from chargewarden.daemon import Daemon
from chargewarden.policy import ChargeMode, Limits
from fakes import FakeBackend, FakeCallFile, FakeEvents, FakePower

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


    def change(self, method, *args):
        """Change something like a client does: decide first, then use the hardware."""
        writes = len(self.backend.applied)
        getattr(self.daemon, method)(*args)
        self.assertEqual(len(self.backend.applied), writes)
        self.daemon.check()


class CheckTest(DaemonTestCase):
    def test_cycle_applies_only_changes(self):
        self.assertEqual(self.check(74), [])  # already allowed
        self.assertEqual(self.check(78), [])
        self.assertEqual(self.check(80), [STOPPED])
        self.assertEqual(self.check(78), [])
        self.assertEqual(self.check(75), [ALLOWED])

    def test_start_between_limits_uses_the_reported_mode(self):
        for mode in (ALLOWED, STOPPED):
            with self.subTest(mode=mode):
                self.setUp()
                self.backend.mode = mode
                self.assertEqual(self.check(78), [])
                self.assertEqual(self.daemon.status()["charging"], mode.value)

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

    def test_reconnect_and_reapply_are_logged(self):
        self.check(80)
        with self.assertLogs(level="INFO") as logs:
            self.check(79, on_ac=False)
            self.check(79, on_ac=True)
            self.backend.mode = ALLOWED
            self.check(79)
        self.assertEqual(
            [text for record in logs.records
             if "took" not in (text := record.getMessage())],
            [
                "charger disconnected",
                "charger connected",
                "charging stopped applied again "
                "(charger connected, firmware reported: stopped)",
                "charging stopped applied again (firmware reported: allowed)",
            ],
        )

    def test_start_is_not_logged_as_connecting(self):
        with self.assertLogs(level="INFO") as logs:
            self.check(80)
        self.assertNotIn("connected", " ".join(logs.output))

    def test_applied_once_after_waking_up(self):
        self.check(80)
        self.slept += 600
        with self.assertLogs(level="INFO") as logs:
            self.assertEqual(self.check(80), [STOPPED])
        self.assertIn("woke up from sleep", logs.output[0])
        self.assertIn("(woke up, firmware reported: stopped)", logs.output[-1])
        self.assertEqual(self.check(80), [])

    def test_waking_up_on_battery_writes_nothing(self):
        self.check(80)
        self.slept += 600
        self.assertEqual(self.check(79, on_ac=False), [])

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
        self.change("set_limits", Limits(75, 90))
        self.assertEqual(self.backend.applied, [ALLOWED])

    def test_keep_still_applies_afterwards(self):
        self.change("set_limits", Limits(75, 90))
        self.assertEqual(self.check(89), [])
        self.assertEqual(self.check(90), [STOPPED])
        self.assertEqual(self.check(80), [])
        self.assertEqual(self.check(75), [ALLOWED])

    def test_at_or_above_the_new_max_stays_stopped(self):
        for limits in (Limits(70, 80), Limits(60, 70)):
            with self.subTest(limits=limits):
                self.change("set_limits", limits)
                self.assertIs(self.backend.mode, STOPPED)
                self.assertEqual(self.backend.applied, [])

    def test_same_limits_change_nothing(self):
        self.check(78)
        self.change("set_limits", Limits(75, 80))
        self.assertEqual(self.backend.applied, [])

    def test_on_battery_it_takes_effect_when_the_charger_is_connected(self):
        self.check(79, on_ac=False)
        self.change("set_limits", Limits(75, 90))
        self.assertEqual(self.backend.applied, [])
        self.assertEqual(self.check(79, on_ac=True), [ALLOWED])

    def test_on_battery_above_the_new_max_keeps_the_earlier_stop(self):
        self.check(79, on_ac=False)
        self.change("set_limits", Limits(60, 70))
        self.assertEqual(self.check(65, on_ac=True), [STOPPED])

    def test_reset_follows_the_same_rule(self):
        self.change("set_limits", Limits(50, 60))
        self.check(78)
        self.change("reset")
        self.assertIs(self.backend.mode, ALLOWED)


class OnOffTest(DaemonTestCase):
    def test_off_charges_to_100_and_on_applies_the_limits_at_once(self):
        self.check(90)
        self.change("set_enabled", False)
        self.assertIs(self.backend.mode, ALLOWED)
        for level in (95, 100, 80, 70):
            self.assertEqual(self.check(level), [])
        self.assertEqual(self.daemon.limits, Limits())
        self.power.level = 90
        self.change("set_enabled", True)
        self.assertIs(self.backend.mode, STOPPED)

    def test_off_corrects_a_stop_from_the_firmware(self):
        self.change("set_enabled", False)
        self.backend.mode = STOPPED
        self.assertEqual(self.check(90), [ALLOWED])

    def test_off_on_battery_takes_effect_when_the_charger_is_connected(self):
        self.check(90)
        self.check(90, on_ac=False)
        self.change("set_enabled", False)
        self.assertEqual(self.check(90, on_ac=True), [ALLOWED])

    def test_off_is_remembered_after_a_restart(self):
        self.change("set_limits", Limits(55, 60))
        self.change("set_enabled", False)
        self.backend.mode = STOPPED
        self.daemon = Daemon(self.backend, self.power, self.config_path)
        self.assertFalse(self.daemon.enabled)
        self.assertEqual(self.daemon.limits, Limits(55, 60))
        self.assertEqual(self.check(90), [ALLOWED])

    def test_changes_that_turn_it_on(self):
        for change in (("set_limits", Limits()), ("start_full",), ("reset",)):
            with self.subTest(change[0]):
                self.change("set_enabled", False)
                self.change(*change)
                self.assertTrue(self.daemon.enabled)
                self.assertTrue(config.load(self.config_path).enabled)

    def test_on_and_off_cancel_a_full_charge(self):
        self.power.level = 90
        for enabled in (True, False):
            self.change("start_full")
            self.change("set_enabled", enabled)
            self.assertFalse(self.daemon.full)
            self.assertIs(self.backend.mode, STOPPED if enabled else ALLOWED)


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


class EventLoopTest(DaemonTestCase):
    """The real loop in a thread, with fake events and hardware."""

    def setUp(self):
        super().setUp()
        self.events = FakeEvents()
        self.addCleanup(self.events.close)
        self.enterContext(mock.patch.object(daemon, "FOLLOW_UP_DELAYS", ()))

    def start(self, events=True, settle=True):
        stop_fd, write_fd = os.pipe()
        self.signal_fd = write_fd
        listener = control.listen(self.dir / "sock")
        source = self.events if events else None
        thread = threading.Thread(
            target=self.daemon.run, args=(stop_fd, listener, source)
        )
        thread.start()

        def stop():
            os.write(write_fd, b"x")
            thread.join(timeout=10)
            listener.close()
            os.close(stop_fd)
            os.close(write_fd)

        self.addCleanup(stop)
        if settle:
            self.wait_for(lambda: self.backend.reads)
            self.wait_until_quiet()

    def wait_for(self, condition):
        deadline = time.monotonic() + 5
        while not condition():
            self.assertLess(time.monotonic(), deadline, "timed out")
            time.sleep(0.005)

    def wait_until_quiet(self):
        """Return once the service has made no more reads for a while."""
        while True:
            reads = self.backend.reads
            time.sleep(0.1)
            if self.backend.reads == reads:
                return

    def replug(self):
        self.power.on_ac = False
        self.events.send()
        self.wait_for(lambda: self.daemon._was_on_ac is False)
        self.backend.applied.clear()
        self.backend.mode = ALLOWED  # what the firmware does on board 8BA5
        self.power.on_ac = True
        self.events.send()

    def test_replug_is_corrected_at_once(self):
        self.power.level = 80
        self.start()
        self.replug()
        self.wait_for(lambda: self.backend.applied == [STOPPED])

    def test_wake_up_signal_leads_to_an_immediate_check(self):
        self.power.level = 80
        self.start()
        self.backend.mode = ALLOWED  # forgotten during sleep
        self.slept += 600
        with mock.patch.object(daemon, "FOLLOW_UP_DELAYS", (0.15,)):
            os.write(self.signal_fd, bytes([signal.SIGUSR1]))
            self.wait_for(lambda: self.backend.applied == [STOPPED, STOPPED])
            self.backend.mode = ALLOWED  # and again shortly after
            self.wait_for(lambda: self.backend.applied == [STOPPED] * 3)

    def test_every_event_leads_to_a_check(self):
        self.start()
        self.events.send()
        self.wait_for(lambda: self.backend.reads == 2)
        self.power.level = 80
        self.events.send()
        self.wait_for(lambda: self.backend.mode is STOPPED)

    def test_extra_checks_after_connecting(self):
        self.power.level = 80
        self.start()
        with mock.patch.object(daemon, "FOLLOW_UP_DELAYS", (0.15, 0.3)):
            self.replug()
            self.wait_for(lambda: self.backend.applied == [STOPPED])
            self.backend.mode = ALLOWED  # changed again, without any event
            self.wait_for(lambda: self.backend.applied == [STOPPED, STOPPED])
            self.backend.mode = ALLOWED
            self.wait_for(lambda: self.backend.applied == [STOPPED] * 3)

    def test_events_caused_by_writing_do_not_loop(self):
        self.power.level = 80
        self.backend.on_apply = self.events.send
        self.start()
        self.assertEqual(self.backend.applied, [STOPPED])
        self.replug()
        self.wait_for(lambda: self.backend.applied)
        self.wait_until_quiet()
        self.assertEqual(self.backend.applied, [STOPPED])

    def test_firmware_that_ignores_the_mode_does_not_loop(self):
        self.power.level = 80
        self.backend.stubborn = True
        self.backend.on_apply = self.events.send
        self.start()
        self.assertEqual(len(self.backend.applied), 1 + daemon.MAX_REPEATS)
        self.assertIn("does not keep the mode", self.daemon.status()["error"])

    def test_regular_check_works_without_or_with_broken_events(self):
        for events in (False, True):
            with self.subTest(events=events):
                self.setUp()
                self.events.failing = True
                with mock.patch.object(daemon, "CHECK_INTERVAL", 0.05):
                    self.start(events, settle=False)
                    self.events.send()
                    self.power.level = 80
                    self.wait_for(lambda: self.backend.mode is STOPPED)

    def test_socket_that_cannot_be_opened(self):
        with mock.patch.object(
            daemon.PowerEvents, "open", side_effect=PermissionError("no")
        ):
            self.assertIsNone(daemon.open_events())


class LoadLimitsTest(DaemonTestCase):
    def test_broken_config_falls_back_to_defaults(self):
        self.config_path.write_text("min = 200")
        settings, error = daemon.load_settings(self.config_path)
        self.assertEqual(settings, config.Settings(Limits(), True))
        self.assertIn("200", error)


SERVICE_SCRIPT = """
import sys
from pathlib import Path
from chargewarden.backends.hp_acpi import HpAcpiBackend
from chargewarden.daemon import Daemon, serve
from chargewarden.power import PowerSupply
root = Path(sys.argv[1])
backend = HpAcpiBackend(root / "call", root / "board", root / "lock")
service = Daemon(backend, PowerSupply(root / "power"), root / "config.toml")
sys.exit(serve(service, backend.name, root / "sock", None))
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
        process.send_signal(signal.SIGUSR1)  # check now, do not stop
        while len(fake.calls) < 4 and time.monotonic() < deadline:
            time.sleep(0.01)
        process.send_signal(signal.SIGTERM)
        self.assertEqual(process.wait(timeout=10), 0)
        self.assertEqual(fake.calls, [read, stop, read, stop, allow])
