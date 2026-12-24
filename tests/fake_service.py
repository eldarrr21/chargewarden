"""The real service on fake hardware, to try clients such as the GNOME extension.

    PYTHONPATH=src python3 tests/fake_service.py SOCKET [--level 87] [--on-battery]

It never touches the battery of this computer. Stop it with Ctrl+C.
"""

import argparse
import logging
import os
import signal
import tempfile
from pathlib import Path
from unittest import mock

from chargewarden import config, control
from chargewarden.daemon import Daemon
from chargewarden.policy import ChargeMode, Limits
from chargewarden.power import PowerReading
from fakes import FakeBackend, FakePower


class FakeLaptop(FakePower):
    """A battery whose status follows the mode of the fake hardware."""

    def __init__(self, backend: FakeBackend, level: int, on_ac: bool) -> None:
        super().__init__(level, on_ac)
        self._backend = backend

    def read(self) -> PowerReading:
        if not self.on_ac:
            status = "Discharging"
        elif self._backend.mode is ChargeMode.STOPPED:
            status = "Not charging"
        else:
            status = "Full" if self.level == 100 else "Charging"
        return PowerReading(self.level, self.on_ac, status)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("socket", type=Path)
    parser.add_argument("--level", type=int, default=87)
    parser.add_argument("--max", type=int, default=80)
    parser.add_argument("--on-battery", action="store_true")
    parser.add_argument("--not-admin", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    stop_fd, write_fd = os.pipe()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: os.write(write_fd, b"x"))
    with (
        tempfile.TemporaryDirectory() as tmp,
        mock.patch.object(control, "is_admin", return_value=not args.not_admin),
    ):
        config_path = Path(tmp) / "config.toml"
        config.save(Limits(args.max - 5, args.max), config_path)
        backend = FakeBackend()
        laptop = FakeLaptop(backend, args.level, not args.on_battery)
        daemon = Daemon(backend, laptop, config_path)
        with control.listen(args.socket) as listener:
            daemon.run(stop_fd, listener)


if __name__ == "__main__":
    main()
