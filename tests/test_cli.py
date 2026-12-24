import contextlib
import io
import unittest
from unittest import mock

from chargewarden import cli, control

STATUS = {
    "level": 78, "on_ac": True, "battery_status": "Not charging", "min": 75,
    "max": 80, "full": False, "charging": "stopped", "error": None,
    "config_error": None,
}


class CliTest(unittest.TestCase):
    def run_cli(self, *argv, euid=1000, **reply):
        self.out, self.err = io.StringIO(), io.StringIO()
        with (
            mock.patch("os.geteuid", return_value=euid),
            mock.patch.object(control, "request", **reply) as self.request,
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
            ({"level": None}, "Battery:   unknown"),
            ({"error": "lock timeout"}, "Problem:   lock timeout"),
            ({"config_error": "bad file"}, "bad file; using the defaults"),
        ]:
            with self.subTest(changes):
                self.assertIn(expected, cli.format_status(STATUS | changes))

    def test_set_sends_both_limits_and_explains_min(self):
        self.assertEqual(self.run_cli("set", "60", "70", return_value=STATUS), 0)
        self.request.assert_called_once_with("set", min=60, max=70)
        self.assertIn("does not stop the battery from draining", self.out.getvalue())

    def test_full_and_reset(self):
        for command in ("full", "reset"):
            self.assertEqual(self.run_cli(command, return_value=STATUS), 0)
            self.request.assert_called_once_with(command)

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
