"""HP backend: charge control through firmware calls in /proc/acpi/call."""

import fcntl
import logging
import os
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from chargewarden.backends.base import Backend, BackendError, Status
from chargewarden.policy import ChargeMode

log = logging.getLogger(__name__)

# Boards on which the calls below were verified on real hardware.
SUPPORTED_BOARDS = frozenset({"8BA5"})

# SAFETY: these are the only calls this program may ever send. Other SBCO modes
# are dangerous: 6 and 7 reportedly trigger ship/storage modes that can leave
# the battery disabled. Never build a call from a variable, and never write back
# a value that was read: read and write values use different numbers.
READ_MODE = r"\_SB.WMID.GBCO"
ALLOW_CHARGING = r"\_SB.WMID.SBCO 0 0 0 0"
STOP_CHARGING = r"\_SB.WMID.SBCO 0 5 0 0"
PERMITTED_CALLS = frozenset({READ_MODE, ALLOW_CHARGING, STOP_CHARGING})

SET_CALLS = {
    ChargeMode.ALLOWED: ALLOW_CHARGING,
    ChargeMode.STOPPED: STOP_CHARGING,
}

REPORTED_MODES = {
    0x00: ChargeMode.ALLOWED,
    0x01: ChargeMode.ALLOWED,
    0x02: None,  # usually on battery: says nothing about whether charging is allowed
    0x04: ChargeMode.STOPPED,
}

_BYTE = r"0x[0-9a-f]{2}"
_READ_REPLY = re.compile(
    rf"\[0x0, 0x4, \{{({_BYTE}), {_BYTE}, {_BYTE}, {_BYTE}\}}\]"
)

# The kernel module returns nothing at all if the read buffer is too small for
# the whole reply (at most 256 bytes).
_READ_SIZE = 4096


class HpAcpiBackend(Backend):
    name = "hp-acpi"

    def __init__(
        self,
        call_path: Path = Path("/proc/acpi/call"),
        board_path: Path = Path("/sys/class/dmi/id/board_name"),
        lock_path: Path = Path("/run/chargewarden/lock"),
        lock_timeout: float = 5.0,
    ) -> None:
        self._call_path = call_path
        self._board_path = board_path
        self._lock_path = lock_path
        self._lock_timeout = lock_timeout
        self._last_unknown: int | None = None

    def is_supported(self) -> bool:
        return self.board_is_allowed() and self._call_path.exists()

    def get_status(self) -> Status:
        reply = self._call(READ_MODE)
        match = _READ_REPLY.fullmatch(reply)
        if not match:
            raise BackendError(f"unexpected reply when reading the mode: {reply!r}")
        value = int(match[1], 16)
        if value in REPORTED_MODES:
            self._last_unknown = None
        elif value != self._last_unknown:  # log once, not on every poll
            log.warning("firmware reports unknown charge mode 0x%02x", value)
            self._last_unknown = value
        return Status(mode=REPORTED_MODES.get(value), raw=f"0x{value:02x}")

    def apply(self, mode: ChargeMode) -> None:
        reply = self._call(SET_CALLS[mode])
        if not reply.startswith("[0x0,"):
            raise BackendError(f"firmware refused mode {mode.value!r}: {reply!r}")

    def board_is_allowed(self) -> bool:
        """Whether this backend is made for this laptop, with or without driver."""
        try:
            board = self._board_path.read_text().strip()
        except (OSError, UnicodeDecodeError):
            return False
        return board in SUPPORTED_BOARDS

    def _call(self, call: str) -> str:
        """Send one call and return its reply. Every firmware access ends here."""
        if call not in PERMITTED_CALLS:
            raise ValueError(f"firmware call not permitted: {call!r}")
        if not self.board_is_allowed():
            raise BackendError("this board is not on the list of supported boards")
        try:
            with self._locked():
                self._write(call.encode("ascii"))
                reply = self._read()
        except OSError as error:
            raise BackendError(f"firmware call failed: {error}") from error
        return reply.replace(b"\0", b"").decode("ascii", "replace").strip()

    def _write(self, data: bytes) -> None:
        # No O_CREAT: if the kernel module is not loaded this must fail.
        fd = os.open(self._call_path, os.O_WRONLY | os.O_CLOEXEC)
        try:
            # One write is one firmware call, so it must not be split.
            if os.write(fd, data) != len(data):
                raise OSError("incomplete write")
        finally:
            os.close(fd)

    def _read(self) -> bytes:
        fd = os.open(self._call_path, os.O_RDONLY | os.O_CLOEXEC)
        try:
            # Reading to the end also makes the module forget the reply, so an
            # old one can't be mistaken for a new one.
            reply = b""
            while chunk := os.read(fd, _READ_SIZE):
                reply += chunk
            return reply
        finally:
            os.close(fd)

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """Keep other ChargeWarden processes out between write and read."""
        self._lock_path.parent.mkdir(exist_ok=True)
        fd = os.open(self._lock_path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            deadline = time.monotonic() + self._lock_timeout
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("timed out waiting for the lock") from None
                    time.sleep(0.05)
            yield
        finally:
            os.close(fd)  # also releases the lock
