"""Fakes, so the tests never touch /proc/acpi/call or real /sys files."""

import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

from chargewarden.backends.base import Backend, BackendError, Status
from chargewarden.policy import ChargeMode
from chargewarden.power import PowerReading


class FakeCallFile:
    """A named pipe that behaves like /proc/acpi/call: write a call, read a reply.

    The backend does its real file I/O against it. `replies` maps a call to its
    reply; `calls` records everything that was written.
    """

    def __init__(self, path: Path, replies: dict[str, bytes]) -> None:
        self.path = path
        self.replies = replies
        self.calls: list[str] = []
        self._closing = False
        os.mkfifo(path)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while True:
            call = self.path.read_bytes().decode()
            if self._closing:
                return
            self.calls.append(call)
            self.path.write_bytes(self.replies.get(call, b"Error: AE_NOT_FOUND\0"))

    def close(self) -> None:
        self._closing = True
        self.path.write_bytes(b"")
        self._thread.join(timeout=5)


class FakeEvents:
    """Stands in for PowerEvents. `send()` makes it readable."""

    def __init__(self) -> None:
        self._read_fd, self._write_fd = os.pipe()
        self.failing = False

    def fileno(self) -> int:
        return self._read_fd

    def send(self) -> None:
        os.write(self._write_fd, b"x")

    def drain(self) -> bool:
        if self.failing:
            raise OSError("socket failed")
        return bool(os.read(self._read_fd, 4096))

    def close(self) -> None:
        os.close(self._read_fd)
        os.close(self._write_fd)


class FakePower:
    """Stands in for PowerSupply. Set the attributes to change the readings."""

    def __init__(self, level: int | None, on_ac: bool = True) -> None:
        self.level = level
        self.on_ac = on_ac
        self.status: str | None = None

    def read(self) -> PowerReading:
        return PowerReading(self.level, self.on_ac, self.status)


class FakeBackend(Backend):
    """Hardware that does what it is told, unless `broken`."""

    name = "fake"

    def __init__(self, mode: ChargeMode | None = ChargeMode.ALLOWED) -> None:
        self.mode = mode
        self.broken = False
        self.applied: list[ChargeMode] = []
        self.reads = 0
        self.stubborn = False  # accepts a mode but does not use it
        self.on_apply: Callable[[], None] = lambda: None
        self.delay = 0.0  # seconds that apply() takes

    def is_supported(self) -> bool:
        return True

    def get_status(self) -> Status:
        if self.broken:
            raise BackendError("broken")
        self.reads += 1
        return Status(self.mode, "fake")

    def apply(self, mode: ChargeMode) -> None:
        if self.broken:
            raise BackendError("broken")
        time.sleep(self.delay)
        if not self.stubborn:
            self.mode = mode
        # Last, because tests wait for it and then change the mode themselves.
        self.applied.append(mode)
        self.on_apply()
