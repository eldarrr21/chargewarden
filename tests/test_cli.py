import contextlib
import io
import unittest
from unittest import mock

from chargewarden import cli, control, detect

STATUS = {
    "level": 78, "on_ac": True, "battery_status": "Not charging", "min": 75,
    "max": 80, "enabled": True, "full": False, "charging": "stopped", "error": None,
    "config_error": None,
}


LAPTOP = STATUS | {
    "cap": {"min": 75, "max": 80, "batteries": [
        {"name": "BAT0", "level": 78, "min": 75, "max": 80}]},
    "has_min": True, "warnings": [], "tested": True, "report_url": "https://report",
}


class CliTest(unittest.TestCase):
    def run_cli(self, *argv, euid=1000, **reply):
        self.out, self.err = io.StringIO(), io.StringIO()
        with (
            mock.patch("os.geteuid", return_value=euid),
            mock.patch.object(control, "request", **reply) as self.request,
            mock.patch("time.sleep"),
            contextlib.redirect_stdout(self.out),
            contextlib.redirect_stderr(self.err),
        ):
            return cli.main(list(argv))

    def test_status(self):
        self.assertEqual(self.run_cli("status", return_value=STATUS), 0)
        self.assertEqual(
            self.out.getvalue(),
            "Battery:   78% (Not charging)\n"
            "Charger:   connected\n"
            "Limit:     on\n"
            "Limits:    min 75%, max 80%\n"
            "Charging:  stopped, starts again at 75% or below\n",
        )

    def test_charging_line(self):
        for changes, expected in [
            ({"charging": "allowed"}, "allowed, stops at 80%"),
            ({"charging": None}, "unknown"),
            ({"on_ac": False}, "running on battery"),
            ({"full": True}, "to 100% once, then back to the limits"),
            ({"full": True, "on_ac": False}, "when the charger is connected"),
            ({"enabled": False, "charging": "allowed"}, "allowed, no limit"),
            ({"enabled": False}, "Limit:     off\n"),
            ({"enabled": False}, "max 80% (used when turned on)\n"),
            ({"level": None}, "Battery:   unknown"),
            ({"error": "lock timeout"}, "Problem:   lock timeout"),
            ({"config_error": "bad file"}, "bad file; using the defaults"),
        ]:
            with self.subTest(changes):
                self.assertIn(expected, cli.format_status(STATUS | changes))

    def test_laptop_that_keeps_the_limit_itself(self):
        self.assertEqual(cli.format_status(LAPTOP), cli.format_status(STATUS))
        two = [{"name": "BAT0", "level": 70, "min": 75, "max": 80},
               {"name": "BAT1", "level": None, "min": 75, "max": None}]
        for changes, expected in [
            ({"cap": None}, "min 75%, max 80%"),
            ({"max": 60, "min": 55}, "Your laptop only supports 80%, not 60%."),
            ({"max": 60, "min": 55}, "min 75%, max 80%\n"),
            ({"max": 90, "cap": {"min": 0, "max": 100, "batteries": []}},
             "Your laptop does not support 90%. It charges to 100%."),
            ({"max": 50, "cap": {"min": 50, "max": 55, "batteries": []}},
             "It uses 55% instead."),
            ({"cap": {"min": None, "max": None, "batteries": []}},
             "does not confirm the limit"),
            ({"has_min": False}, "max 80%, this laptop decides itself"),
            ({"has_min": False}, "Charging:  stopped\n"),
            ({"cap": {"min": 75, "max": 80, "batteries": two}},
             "BAT0:      70%, max 80%\nBAT1:      unknown, max unknown"),
            ({"warnings": ["tlp", "gnome"]}, "Warning:   TLP also sets"),
            ({"warnings": ["tlp", "gnome"]}, "Warning:   GNOME's own"),
            ({"tested": False}, "not tested yet"),
            ({"tested": False}, "https://report"),
        ]:
            with self.subTest(changes):
                self.assertIn(expected, cli.format_status(LAPTOP | changes) + "\n")

    def test_says_why_the_service_does_not_run(self):
        missing = control.NotRunningError("the service is not running")
        for found, expected in ((detect.UNSUPPORTED, detect.REPORT_URL),
                                (detect.NO_DRIVER, "apt install acpi-call-dkms"),
                                (object(), "the service is not running")):
            with mock.patch.object(detect, "find_backend", return_value=found):
                self.assertEqual(self.run_cli("status", side_effect=missing), 1)
            self.assertIn(expected, self.err.getvalue())

    def test_set_sends_both_limits_and_explains_min(self):
        self.assertEqual(self.run_cli("set", "60", "70", return_value=STATUS), 0)
        self.assertEqual(self.request.mock_calls,
                         [mock.call("set", min=60, max=70), mock.call("status")])
        self.assertIn("does not stop the battery from draining", self.out.getvalue())

    def test_other_commands(self):
        for command in ("on", "off", "full", "reset"):
            self.assertEqual(self.run_cli(command, return_value=STATUS), 0)
            self.assertEqual(self.request.mock_calls,
                             [mock.call(command), mock.call("status")])

    def test_shows_an_error_of_the_firmware_call_after_the_answer(self):
        self.run_cli("off", side_effect=[STATUS, STATUS | {"error": "firmware refused"}])
        self.assertIn("firmware refused", self.out.getvalue())

    def test_waits_for_the_battery_status(self):
        for charging, early, late in (
            ("stopped", "Charging", "Not charging"),
            ("allowed", "Not charging", "Charging"),
        ):
            first = STATUS | {"charging": charging, "battery_status": early}
            last = STATUS | {"charging": charging, "battery_status": late}
            for argv in (["set", "60", "70"], ["full"], ["reset"]):
                with self.subTest(argv, charging=charging):
                    self.run_cli(*argv, side_effect=[first, first, first, last])
                    self.assertIn(f"({late})", self.out.getvalue())

    def test_does_not_wait_without_reason_or_forever(self):
        unsettled = STATUS | {"battery_status": "Charging"}
        for argv, changes, requests in (
            (["status"], {}, 1),
            (["reset"], {"on_ac": False}, 2),
            (["reset"], {"error": "broken"}, 2),
            (["reset"], {"charging": "allowed", "level": 100}, 2),
        ):
            with self.subTest(argv, **changes):
                self.run_cli(*argv, return_value=unsettled | changes)
                self.assertEqual(self.request.call_count, requests)
        with mock.patch.object(cli, "SETTLE_TIMEOUT", 0.01):
            self.assertEqual(self.run_cli("reset", return_value=unsettled), 0)

    def test_error_from_the_service(self):
        error = control.ControlError("not running")
        self.assertEqual(self.run_cli("status", side_effect=error), 1)
        self.assertIn("not running", self.err.getvalue())

    def test_refuses_to_run_as_root(self):
        self.assertEqual(self.run_cli("status", euid=0), 1)
        self.request.assert_not_called()

    def test_wrong_arguments(self):
        for argv in ([], ["set", "60"], ["set", "a", "b"], ["other"]):
            with self.subTest(argv), self.assertRaises(SystemExit):
                self.run_cli(*argv)
