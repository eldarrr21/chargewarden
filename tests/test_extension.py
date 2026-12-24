"""Test the parts of the GNOME extension that work without a desktop."""

import itertools
import json
import shutil
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path

from chargewarden import __version__, conflicts, control, daemon, detect
from chargewarden.daemon import Daemon
from chargewarden.limit_daemon import LimitDaemon
from chargewarden.policy import Limits
from fake_drivers import LG, FakeSysfs, ThinkPad
from fakes import FakeBackend
from test_control import ControlTestCase
from test_daemon import DaemonTestCase

PROJECT = Path(__file__).parents[1]
EXTENSION = PROJECT / "extension"
SCRIPTS = Path(__file__).parent / "extension"


def gjs(script, *args):
    return subprocess.run(["gjs", "-m", SCRIPTS / script, *args],
                          capture_output=True, text=True, timeout=30)


class FilesTest(unittest.TestCase):
    def test_metadata(self):
        metadata = json.loads((EXTENSION / "metadata.json").read_text())
        self.assertEqual(metadata["version-name"], __version__)
        self.assertEqual(metadata["shell-version"], ["46", "47", "48", "49", "50"])

    def test_same_values_as_the_service(self):
        client = (EXTENSION / "client.js").read_text()
        self.assertIn(f"SOCKET_PATH = '{control.SOCKET_PATH}'", client)
        self.assertIn(f"EXIT_UNSUPPORTED = {daemon.EXIT_UNSUPPORTED};", client)
        self.assertIn(f"EXIT_NO_DRIVER = {daemon.EXIT_NO_DRIVER};", client)
        messages = (EXTENSION / "messages.js").read_text()
        for text in (f"'{detect.REPORT_URL}'", f"'{detect.UNSUPPORTED}': {{",
                     f"'{detect.NO_DRIVER}': {{", f"    {conflicts.TLP}: ",
                     f"    {conflicts.GNOME}: "):
            self.assertIn(text, messages)

    def test_no_hardware_access_and_no_blocking_calls(self):
        for file in EXTENSION.glob("*.js"):
            text = file.read_text()
            for word in ("/proc", "/sys/", "Subprocess", "spawn", "pkexec", "_sync("):
                self.assertNotIn(word, text, file.name)


@unittest.skipUnless(shutil.which("gjs"), "needs gjs")
class MessagesTest(unittest.TestCase):
    def test_texts(self):
        result = gjs("messages.test.js")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "ok\n")


@unittest.skipUnless(shutil.which("gjs"), "needs gjs")
class PredictTest(DaemonTestCase):
    def test_the_menu_predicts_what_the_service_does(self):
        messages = [{"command": name} for name in ("on", "off", "full")]
        messages += [{"command": "set", "min": top - 5, "max": top} for top in (60, 80, 95)]
        cases, expected = [], []
        for level, on_ac, before, message in itertools.product(
            (None, 50, 57, 60, 78, 80, 90, 100), (True, False), messages, messages
        ):
            self.config_path.unlink(missing_ok=True)
            self.power.level, self.power.on_ac = level, True
            service = Daemon(FakeBackend(), self.power, self.config_path)
            service.check()
            self.apply(service, before)
            service.check()
            self.power.on_ac = on_ac
            service.check()
            cases.append((service.status(), message))
            self.apply(service, message)
            expected.append(service.status())
        self.compare(cases, expected)

    def compare(self, cases, expected):
        for start in range(0, len(cases), 200):  # an argument can't be longer
            part = slice(start, start + 200)
            self.compare_part(cases[part], expected[part])

    def compare_part(self, cases, expected):
        result = gjs("predict.test.js", json.dumps(cases))
        self.assertEqual(result.returncode, 0, result.stderr)
        for case, predicted, actual in zip(
            cases, json.loads(result.stdout), expected, strict=True
        ):
            self.assertEqual(predicted, actual, case)

    def test_on_laptops_that_keep_the_limit_themselves(self):
        messages = [{"command": name} for name in ("on", "off", "full")]
        messages += [{"command": "set", "min": top - 5, "max": top} for top in (60, 80, 95)]
        cases, expected = [], []
        for kind in (ThinkPad, LG):
            backend = FakeSysfs(self.dir / kind.__name__, BAT0=kind())
            for level, on_ac, charge, before, message in itertools.product(
                (None, 57, 60, 78, 80, 90, 100), (True, False),
                ("Charging", "Not charging"), messages, messages
            ):
                self.config_path.unlink(missing_ok=True)
                self.power.level, self.power.on_ac = level, on_ac
                self.power.status = charge if on_ac else "Discharging"
                self.power.levels = lambda level=level: {"BAT0": level}
                service = LimitDaemon(backend, self.power, self.config_path,
                                      find_conflicts=list, is_tested=lambda: False)
                service.check()
                self.apply(service, before)
                service.check()
                cases.append((service.status(), message))
                self.apply(service, message)
                expected.append(service.status())
        self.compare(cases, expected)

    def apply(self, service, message):
        if message["command"] == "set":
            service.set_limits(Limits(message["min"], message["max"]))
        elif message["command"] == "full":
            service.start_full()
        else:
            service.set_enabled(message["command"] == "on")


@unittest.skipUnless(shutil.which("gjs"), "needs gjs")
class ClientTest(ControlTestCase):
    def send(self, path=None, *extra, **message):
        result = gjs("client.test.js", path or self.path, json.dumps(message), *extra)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_commands(self):
        reply = self.send(command="status")
        self.assertEqual((reply["status"]["level"], reply["may_change"]), (78, True))
        reply = self.send(command="set", min=55, max=60)
        self.assertEqual((reply["status"]["max"], self.daemon.limits.max), (60, 60))
        self.assertTrue(self.send(command="full")["status"]["full"])
        self.assertFalse(self.send(command="off")["status"]["enabled"])

    def test_errors(self):
        reply = self.send(command="set", min=79, max=80)
        self.assertEqual(reply["code"], "invalid-limits")
        self.assertEqual(self.send(self.dir / "no", command="status")["code"],
                         "not-running")
        self.assertEqual(self.send(None, "cancel", command="status")["code"], "cancelled")

    def test_dead_or_broken_service(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sock"
            with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
                listener.bind(str(path))
                self.assertEqual(self.send(path, command="status")["code"], "not-running")
                listener.listen()
                listener.settimeout(10)
                process = subprocess.Popen(
                    ["gjs", "-m", SCRIPTS / "client.test.js", path, "{}"],
                    stdout=subprocess.PIPE, text=True,
                )
                connection, _ = listener.accept()
                connection.close()
                output, _ = process.communicate(timeout=30)
        self.assertEqual(json.loads(output)["code"], "no-answer")


if __name__ == "__main__":
    unittest.main()
