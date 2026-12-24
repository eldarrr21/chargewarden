import tempfile
import unittest
from pathlib import Path
from unittest import mock

from chargewarden import conflicts, daemon, detect
from chargewarden.backends.hp_acpi import HpAcpiBackend
from chargewarden.backends.sysfs import SysfsBackend
from chargewarden.policy import ChargeMode


class TempCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def write(self, path, text=""):
        path = self.dir / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


class FindBackendTest(TempCase):
    def find(self, board, module=False, files=False):
        self.setUp()
        self.write("board", board)
        if module:
            self.write("call")
        if files:
            self.write("power/BAT0/charge_control_end_threshold", "100")
        hp = HpAcpiBackend(self.dir / "call", self.dir / "board", self.dir / "lock")
        found = detect.find_backend(hp, SysfsBackend(self.dir / "power"))
        return found if isinstance(found, str) else found.name

    def test_hp_board_always_uses_the_firmware(self):
        for files in (False, True):
            self.assertEqual(self.find("8BA5", True, files), "hp-acpi")
            self.assertEqual(self.find("8BA5", False, files), detect.NO_DRIVER)

    def test_other_boards_never_use_it(self):
        for module in (False, True):
            self.assertEqual(self.find("8BA6", module, True), "sysfs")
            self.assertEqual(self.find("8BA6", module, False), detect.UNSUPPORTED)

    def test_exit_codes(self):
        for reason, code in ((detect.UNSUPPORTED, 3), (detect.NO_DRIVER, 4)):
            with (mock.patch.object(detect, "find_backend", return_value=reason),
                  mock.patch.object(detect, "wait_for_drivers"),
                  mock.patch("sys.stderr")):
                self.assertEqual(daemon.main(["--check"]), code)
                self.assertEqual(daemon.main([]), code)
                self.assertEqual(daemon.main(["--after-stop"]), 0)
                # On the HP laptop, charging may still be stopped.
                self.assertEqual(daemon.main(["--release"]),
                                 0 if reason == detect.UNSUPPORTED else code)

    def test_hp_always_ends_with_charging_allowed(self):
        """Also after a crash, during an update and at shutdown."""
        for result in ("success", "signal", "watchdog", "exec-condition"):
            for option in ("--after-stop", "--release"):
                hp = HpAcpiBackend()
                with (mock.patch.object(detect, "find_backend", return_value=hp),
                      mock.patch.object(hp, "apply") as apply,
                      mock.patch.dict("os.environ", SERVICE_RESULT=result),
                      self.assertLogs()):
                    self.assertEqual(daemon.main([option]), 0)
                apply.assert_called_once_with(ChargeMode.ALLOWED)

    def test_drivers_that_load_late_at_boot(self):
        with mock.patch("sys.stderr"), mock.patch.object(detect, "wait_for_drivers"):
            found = [detect.UNSUPPORTED, SysfsBackend(self.dir)]
            with mock.patch.object(detect, "find_backend", side_effect=found):
                self.assertEqual(daemon.main(["--check"]), 0)
        self.write("queue")
        with mock.patch("time.sleep", side_effect=lambda _: (self.dir / "queue").unlink()):
            detect.wait_for_drivers(self.dir / "queue")
        self.write("queue")
        detect.wait_for_drivers(self.dir / "queue", timeout=0)

    def test_no_model_is_called_tested_without_a_report(self):
        self.write("sys_vendor", "LENOVO\n")
        self.write("product_name", "20XX\n")
        self.assertFalse(detect.is_tested(self.dir))
        with mock.patch.object(detect, "TESTED_MODELS", {("LENOVO", "20XX")}):
            self.assertTrue(detect.is_tested(self.dir))
            self.assertFalse(detect.is_tested(self.dir / "missing"))


class ConflictsTest(TempCase):
    def tlp(self, text, extra=""):
        self.setUp()
        wants = self.dir / "etc/systemd/system/multi-user.target.wants"
        wants.mkdir(parents=True)
        (wants / "tlp.service").symlink_to("/usr/lib/systemd/system/tlp.service")
        self.write("etc/tlp.conf", text)
        self.write("etc/tlp.d/10-battery.conf", extra)
        return conflicts.find_conflicts(self.dir)

    def test_tlp(self):
        limit = 'START_CHARGE_THRESH_BAT0=75\nSTOP_CHARGE_THRESH_BAT0="80"\n'
        for text, extra, expected in (
            (limit, "", ["tlp"]), ("", limit, ["tlp"]),
            ("#STOP_CHARGE_THRESH_BAT0=80\nCPU_BOOST_ON_AC=1\n", "", []),
            ('STOP_CHARGE_THRESH_BAT0=""\n', limit.splitlines()[1], []),
            ("TLP_ENABLE=0\n" + limit, "", []),
        ):
            with self.subTest(text=text, extra=extra):
                self.assertEqual(self.tlp(text, extra), expected)
        self.tlp(limit)
        (self.dir / "etc/systemd/system/multi-user.target.wants/tlp.service").unlink()
        self.assertEqual(conflicts.find_conflicts(self.dir), [])  # installed but disabled

    def test_gnome(self):
        for text, expected in (("1", ["gnome"]), ("0", []), ("", [])):
            self.write("var/lib/upower/charging-threshold-status", text)
            self.assertEqual(conflicts.find_conflicts(self.dir), expected)

    def test_nothing_installed(self):
        self.assertEqual(conflicts.find_conflicts(self.dir), [])


if __name__ == "__main__":
    unittest.main()
