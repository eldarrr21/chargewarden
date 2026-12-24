"""The real service on fake hardware, to try clients such as the GNOME extension.

    PYTHONPATH=src python3 tests/fake_service.py SOCKET [--level 87] [--on-battery]

It never touches the battery of this computer. Stop it with Ctrl+C.
"""

import argparse
import logging
import os
import signal
import tempfile
import time
from pathlib import Path
from unittest import mock

from chargewarden import config, control
from chargewarden.daemon import Daemon
from chargewarden.limit_daemon import LimitDaemon
from chargewarden.policy import ChargeMode, Limits
from chargewarden.power import PowerReading
from fake_drivers import LG, Dell, FakeSysfs, MaxOnly, ThinkPad
from fakes import FakeBackend, FakePower

LAPTOPS = {"thinkpad": ThinkPad, "dell": Dell, "lg": LG, "samsung": MaxOnly}


class FakeLaptop(FakePower):
    """A battery whose status follows the mode of the fake hardware.

    `slow` uses the delays measured on board 8BA5 on 2026-12-24.
    """

    def __init__(
        self, backend: FakeBackend, level: int, on_ac: bool, slow: bool = False
    ) -> None:
        super().__init__(level, on_ac)
        self._read_delay = 0.05 if slow else 0.0
        self._status_delay = 4.0 if slow else 0.0
        self._changes = [(0.0, backend.mode)]
        backend.delay = 1.0 if slow else 0.0
        backend.on_apply = lambda: self._changes.append(
            (time.monotonic() + self._status_delay, backend.mode))

    def read(self) -> PowerReading:
        time.sleep(self._read_delay)
        mode = [mode for due, mode in self._changes if due <= time.monotonic()][-1]
        if not self.on_ac:
            status = "Discharging"
        elif mode is ChargeMode.STOPPED:
            status = "Not charging"
        else:
            status = "Full" if self.level == 100 else "Charging"
        return PowerReading(self.level, self.on_ac, status)


class FakeOtherLaptop(FakePower):
    """Keeps the limit itself, as the fake driver was told."""

    def __init__(self, driver, level: int, on_ac: bool) -> None:
        super().__init__(level, on_ac)
        self._driver = driver

    def read(self) -> PowerReading:
        if not self.on_ac:
            status = "Discharging"
        else:
            full = self.level >= self._driver.charges_to
            status = "Not charging" if full else "Charging"
        return PowerReading(self.level, self.on_ac, status)

    def levels(self) -> dict[str, int]:
        return {"BAT0": self.level}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("socket", type=Path)
    parser.add_argument("--level", type=int, default=87)
    parser.add_argument("--max", type=int, default=80)
    parser.add_argument("--on-battery", action="store_true")
    parser.add_argument("--not-admin", action="store_true")
    parser.add_argument("--off", action="store_true")
    parser.add_argument("--full-disk", action="store_true", help="refuse every change")
    parser.add_argument("--slow", action="store_true", help="as slow as real hardware")
    parser.add_argument("--laptop", choices=LAPTOPS, help="with the kernel files")
    parser.add_argument("--warning", action="append", default=[], help="tlp or gnome")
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
        config.save(
            config.Settings(Limits(args.max - 5, args.max), not args.off), config_path
        )
        if args.full_disk:
            config.save = mock.Mock(side_effect=OSError("disk full"))
        if args.laptop:
            driver = LAPTOPS[args.laptop]()
            daemon = LimitDaemon(
                FakeSysfs(Path(tmp), BAT0=driver),
                FakeOtherLaptop(driver, args.level, not args.on_battery),
                config_path,
                find_conflicts=lambda: args.warning,
                is_tested=lambda: False,
            )
        else:
            backend = FakeBackend()
            laptop = FakeLaptop(backend, args.level, not args.on_battery, args.slow)
            daemon = Daemon(backend, laptop, config_path)
        with control.listen(args.socket) as listener:
            daemon.run(stop_fd, listener)


if __name__ == "__main__":
    main()
