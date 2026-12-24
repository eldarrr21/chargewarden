import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from chargewarden import config, control
from chargewarden.daemon import Daemon
from chargewarden.policy import ChargeMode, Limits
from fakes import FakeBackend, FakePower


class ControlTestCase(unittest.TestCase):
    """A real socket with a real Daemon on fake hardware."""

    admin = True

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.path = self.dir / "sock"
        self.config_path = self.dir / "config.toml"
        self.power = FakePower(level=78)
        self.backend = FakeBackend()
        self.enterContext(self.assertLogs(level="DEBUG"))
        control.log.info("start")
        self.daemon = Daemon(self.backend, self.power, self.config_path)
        self.daemon.check()
        self.enterContext(
            mock.patch.object(control, "is_admin", return_value=self.admin)
        )

        stop_fd, self.write_fd = os.pipe()
        listener = control.listen(self.path)
        thread = threading.Thread(target=self.daemon.run, args=(stop_fd, listener))
        thread.start()

        def stop():
            os.write(self.write_fd, b"x")
            thread.join(timeout=10)
            listener.close()
            os.close(stop_fd)
            os.close(self.write_fd)

        self.addCleanup(stop)

    def request(self, command, **arguments):
        return control.request(command, self.path, **arguments)

    def change(self, command, **arguments):
        """Return the answer once the firmware call that follows it is finished."""
        status = self.request(command, **arguments)
        self.request("status")
        return status

    def send_raw(self, data):
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as sock:
            sock.settimeout(5)
            sock.connect(str(self.path))
            sock.send(data)
            return json.loads(sock.recv(4096))


class AdminTest(ControlTestCase):
    def test_status(self):
        status = self.request("status")
        self.assertEqual(
            (status["level"], status["min"], status["max"], status["charging"]),
            (78, 75, 80, "allowed"),
        )

    def test_set_saves_and_acts_at_once(self):
        status = self.change("set", min=60, max=70)
        self.assertEqual(status["charging"], "stopped")
        self.assertEqual((status["min"], status["max"]), (60, 70))
        self.assertIs(self.backend.mode, ChargeMode.STOPPED)
        self.assertEqual(config.load(self.config_path).limits, Limits(60, 70))

    def test_invalid_limits_change_nothing(self):
        for arguments in ({"min": 78, "max": 80}, {"min": "60", "max": 80}, {}):
            with self.subTest(arguments), self.assertRaises(control.ControlError):
                self.request("set", **arguments)
        self.assertEqual(self.daemon.limits, Limits())
        self.assertFalse(self.config_path.exists())

    def test_failed_save_changes_nothing(self):
        self.request("full")
        with mock.patch.object(config, "save", side_effect=OSError("disk full")):
            for command, arguments in (
                ("set", {"min": 50, "max": 60}), ("reset", {}), ("off", {}),
            ):
                with self.assertRaisesRegex(control.ControlError, "disk full"):
                    self.request(command, **arguments)
        self.assertEqual(self.daemon.limits, Limits())
        self.assertTrue(self.daemon.full)
        self.assertTrue(self.daemon.enabled)

    def test_full_and_reset(self):
        self.change("set", min=50, max=60)
        self.assertIs(self.backend.mode, ChargeMode.STOPPED)
        self.assertTrue(self.change("full")["full"])
        self.assertIs(self.backend.mode, ChargeMode.ALLOWED)
        status = self.request("reset")
        self.assertEqual(
            (status["full"], status["min"], status["max"]), (False, 75, 80)
        )
        self.assertEqual(config.load(self.config_path), config.Settings())

    def test_set_cancels_a_full_charge(self):
        self.power.level = 88
        for limits in ({"min": 75, "max": 80}, {"min": 55, "max": 60}):
            self.change("full")
            self.assertIs(self.backend.mode, ChargeMode.ALLOWED)
            self.assertFalse(self.change("set", **limits)["full"])
            self.assertIs(self.backend.mode, ChargeMode.STOPPED)

    def test_on_and_off(self):
        self.power.level = 90
        status = self.change("off")
        self.assertEqual((status["enabled"], status["charging"]), (False, "allowed"))
        self.assertIs(self.backend.mode, ChargeMode.ALLOWED)
        self.assertFalse(config.load(self.config_path).enabled)
        status = self.change("on")
        self.assertEqual((status["enabled"], status["charging"]), (True, "stopped"))
        self.assertIs(self.backend.mode, ChargeMode.STOPPED)

    def test_answers_before_the_slow_firmware_call(self):
        self.backend.delay = 0.5
        start = time.monotonic()
        status = self.request("set", min=50, max=60)
        self.assertLess(time.monotonic() - start, 0.3)
        self.assertEqual(status["charging"], "stopped")
        self.request("status")  # waits for the firmware call
        self.assertGreaterEqual(time.monotonic() - start, 0.5)
        self.assertEqual(self.backend.applied, [ChargeMode.STOPPED])

    def test_firmware_is_used_even_if_the_client_leaves(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as sock:
            sock.connect(str(self.path))
            sock.send(b'{"command": "set", "min": 50, "max": 60}')
        self.request("status")
        self.assertIs(self.backend.mode, ChargeMode.STOPPED)

    def test_replies_for_clients_that_translate(self):
        self.assertIs(self.send_raw(b'{"command": "status"}')["may_change"], True)
        self.assertIs(self.send_raw(b'{"command": "full"}')["may_change"], True)
        for data, code in (
            (b"junk", "invalid-request"),
            (b'{"command": "x"}', "unknown-command"),
            (b'{"command": "set", "min": 79, "max": 80}', "invalid-limits"),
        ):
            self.assertEqual(self.send_raw(data)["code"], code)
        with mock.patch.object(config, "save", side_effect=OSError("disk full")):
            self.assertEqual(self.send_raw(b'{"command": "reset"}')["code"], "save-failed")

    def test_bad_messages_do_not_stop_the_service(self):
        for data in (b"junk", b"\xff", b"[]", b"{}", b"[" * 4000, b'{"command": []}'):
            with self.subTest(data=data[:20]):
                self.assertIn("error", self.send_raw(data))
        self.request("status")

    def test_silent_client_does_not_block_others(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as silent:
            silent.connect(str(self.path))
            self.request("status")


class OtherUserTest(ControlTestCase):
    admin = False

    def test_can_only_read(self):
        self.assertIs(self.send_raw(b'{"command": "status"}')["may_change"], False)
        self.assertEqual(self.send_raw(b'{"command": "full"}')["code"], "not-admin")
        for command, arguments in (
            ("set", {"min": 50, "max": 60}), ("on", {}), ("off", {}), ("full", {}),
            ("reset", {}),
        ):
            with self.subTest(command):
                with self.assertRaisesRegex(control.ControlError, "sudo"):
                    self.request(command, **arguments)
        self.assertEqual(self.daemon.limits, Limits())
        self.assertFalse(self.daemon.full)


class IsAdminTest(unittest.TestCase):
    def check(self, groups):
        user = SimpleNamespace(pw_name="someone", pw_gid=1000)
        with (
            mock.patch("pwd.getpwuid", return_value=user),
            mock.patch("grp.getgrnam", return_value=SimpleNamespace(gr_gid=27)),
            mock.patch("os.getgrouplist", return_value=groups),
        ):
            return control.is_admin(1000)

    def test_group_membership_decides(self):
        self.assertTrue(self.check([1000, 27]))
        self.assertFalse(self.check([1000]))

    def test_root_and_unknown_user(self):
        self.assertTrue(control.is_admin(0))
        with mock.patch("pwd.getpwuid", side_effect=KeyError):
            self.assertFalse(control.is_admin(4242))


class ClientTest(unittest.TestCase):
    def test_service_not_running(self):
        with self.assertRaisesRegex(control.ControlError, "not running"):
            control.request("status", Path("/nonexistent/sock"))
