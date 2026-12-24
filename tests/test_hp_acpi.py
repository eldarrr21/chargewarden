import fcntl
import re
import tempfile
import unittest
from pathlib import Path

from chargewarden.backends import hp_acpi
from chargewarden.backends.base import BackendError
from chargewarden.backends.hp_acpi import HpAcpiBackend
from chargewarden.policy import ChargeMode
from fakes import FakeCallFile

READ = r"\_SB.WMID.GBCO"
ALLOW = r"\_SB.WMID.SBCO 0 0 0 0"
STOP = r"\_SB.WMID.SBCO 0 5 0 0"
SET_OK = b"[0x0, 0x0, {0x00, 0x00, 0x00, 0x00}]\0"

SOURCE_DIR = Path(hp_acpi.__file__).parents[1]


def mode_reply(value: int) -> bytes:
    return b"[0x0, 0x4, {0x%02x, 0xff, 0x00, 0x00}]\0" % value


class HpAcpiTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.board = self.dir / "board_name"
        self.board.write_text("8BA5\n")
        self.lock = self.dir / "lock"
        self.fake = FakeCallFile(
            self.dir / "call", {READ: mode_reply(0x01), ALLOW: SET_OK, STOP: SET_OK}
        )
        self.addCleanup(self.fake.close)
        self.backend = self.make_backend()

    def make_backend(self, **overrides):
        paths = {
            "call_path": self.fake.path,
            "board_path": self.board,
            "lock_path": self.lock,
            "lock_timeout": 0.1,
        }
        return HpAcpiBackend(**(paths | overrides))


class SupportTest(HpAcpiTestCase):
    def test_supported_board(self):
        self.assertTrue(self.backend.is_supported())

    def test_other_boards_are_never_called(self):
        for board in ("8BA6", "8ba5", "", "8BA5X"):
            with self.subTest(board=board):
                self.board.write_text(board)
                self.assertFalse(self.backend.is_supported())
                with self.assertRaises(BackendError):
                    self.backend.get_status()
                with self.assertRaises(BackendError):
                    self.backend.apply(ChargeMode.ALLOWED)
        self.assertEqual(self.fake.calls, [])

    def test_unreadable_board(self):
        self.board.unlink()
        self.assertFalse(self.backend.is_supported())

    def test_missing_call_file_is_reported_and_not_created(self):
        missing = self.dir / "missing"
        backend = self.make_backend(call_path=missing)
        self.assertFalse(backend.is_supported())
        with self.assertRaises(BackendError):
            backend.apply(ChargeMode.ALLOWED)
        self.assertFalse(missing.exists())


class StatusTest(HpAcpiTestCase):
    def test_known_modes(self):
        for value, expected in [
            (0x00, ChargeMode.ALLOWED),
            (0x01, ChargeMode.ALLOWED),
            (0x02, None),
            (0x04, ChargeMode.STOPPED),
        ]:
            with self.subTest(value=value), self.assertNoLogs():
                self.fake.replies[READ] = mode_reply(value)
                status = self.backend.get_status()
                self.assertIs(status.mode, expected)
                self.assertEqual(status.raw, f"0x{value:02x}")

    def test_unknown_mode_is_logged_once(self):
        self.fake.replies[READ] = mode_reply(0x05)
        with self.assertLogs() as logs:
            self.assertIsNone(self.backend.get_status().mode)
            self.assertIsNone(self.backend.get_status().mode)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("0x05", logs.output[0])

    def test_bad_replies(self):
        for reply in (
            b"",
            b"not called\0",
            b"Error: AE_NOT_FOUND\0",
            b"[0x3, 0x4, {0x04, 0xff, 0x00, 0x00}]\0",
            b"[0x0, 0x4, {0x04, 0xff",
            b"\xff\xfe",
        ):
            with self.subTest(reply=reply):
                self.fake.replies[READ] = reply
                with self.assertRaises(BackendError):
                    self.backend.get_status()


class ApplyTest(HpAcpiTestCase):
    def test_sends_exactly_the_verified_calls(self):
        self.backend.apply(ChargeMode.STOPPED)
        self.backend.apply(ChargeMode.ALLOWED)
        self.assertEqual(self.fake.calls, [STOP, ALLOW])

    def test_refused_call(self):
        for reply in (b"Error: AE_NOT_FOUND\0", b"[0x6, 0x0]\0", b""):
            with self.subTest(reply=reply):
                self.fake.replies[STOP] = reply
                with self.assertRaises(BackendError):
                    self.backend.apply(ChargeMode.STOPPED)


class LockTest(HpAcpiTestCase):
    def test_no_call_while_another_process_holds_the_lock(self):
        with self.lock.open("w") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            with self.assertRaises(BackendError):
                self.backend.get_status()
        self.assertEqual(self.fake.calls, [])
        self.backend.get_status()  # works again after release

    def test_lock_is_released_after_an_error(self):
        self.fake.replies[READ] = b"garbage"
        for _ in range(2):
            with self.assertRaisesRegex(BackendError, "unexpected reply"):
                self.backend.get_status()


class SafetyTest(HpAcpiTestCase):
    """Only SBCO modes 0 and 5 may exist. 6 and 7 can disable the battery."""

    def test_permitted_calls_are_exactly_these(self):
        self.assertEqual(hp_acpi.PERMITTED_CALLS, {READ, ALLOW, STOP})

    def test_every_other_call_is_blocked(self):
        calls = [rf"\_SB.WMID.SBCO 0 {n} 0 0" for n in range(256) if n not in (0, 5)]
        calls += [STOP + "\n", STOP + " ", r"\_SB.WMID.SBCO 0 0x6 0 0", ""]
        for call in calls:
            with self.subTest(call=call), self.assertRaises(ValueError):
                self.backend._call(call)
        self.assertEqual(self.fake.calls, [])

    def test_source_contains_no_other_sbco_call(self):
        found = set()
        for path in SOURCE_DIR.rglob("*.py"):
            found.update(re.findall(r"WMID\.SBCO[^\"'\n]*", path.read_text()))
        self.assertEqual(found, {"WMID.SBCO 0 0 0 0", "WMID.SBCO 0 5 0 0"})


if __name__ == "__main__":
    unittest.main()
