"""Batteries with a charge limit that behave like the real kernel drivers.

The rules come from the driver sources in Linux (December 2026): thinkpad_acpi,
dell-laptop, lg-laptop, toshiba_acpi, cros_charge-control and msi-ec. The files exist in
a temporary folder, but reading and writing the limits goes to these classes.
"""

import errno
import os
from pathlib import Path

from chargewarden.backends.sysfs import SysfsBackend

START = "charge_control_start_threshold"
END = "charge_control_end_threshold"
TYPES = "charge_types"


def fail(code):
    raise OSError(code, os.strerror(code))


class Driver:
    """Accepts everything, like system76_acpi."""

    files = (START, END)

    def __init__(self, low=0, high=100):
        self.values = {START: low, END: high}
        self.unreadable = False
        self.broken = False
        self.writes = []

    def show(self, file):
        if self.unreadable:
            fail(errno.EIO)
        return str(self.values[file])

    def store(self, file, text):
        self.writes.append((file, text))
        if self.broken:
            fail(errno.EIO)
        self.set(file, text if file == TYPES else int(text))

    def set(self, file, value):
        self.values[file] = value

    @property
    def charges_to(self):
        return self.values[END]


class ThinkPad(Driver):
    """Also the rule of Framework laptops: min must not be above max."""

    def set(self, file, value):
        low, high = self.values[START], self.values[END]
        if file == START and (value > 99 or value > high):
            fail(errno.EINVAL)
        if file == END and (not 1 <= value <= 100 or value < low):
            fail(errno.EINVAL)
        self.values[file] = value


class Dell(Driver):
    """Moves the written value silently, and uses both only with the type Custom."""

    files = (START, END, TYPES)

    def __init__(self, low=50, high=100, active="Standard"):
        super().__init__(low, high)
        self.values[TYPES] = active

    def show(self, file):
        text = super().show(file)
        if file != TYPES:
            return text
        types = ("Trickle", "Fast", "Standard", "Adaptive", "Custom")
        return " ".join(f"[{t}]" if t == text else t for t in types)

    def set(self, file, value):
        if file == START:
            value = min(max(value, 50), 95, self.values[END] - 5)
        elif file == END:
            value = max(min(max(value, 55), 100), self.values[START] + 5)
        self.values[file] = value

    @property
    def charges_to(self):
        return self.values[END] if self.values[TYPES] == "Custom" else 100


class LG(Driver):
    files = (END,)

    def set(self, file, value):
        if value not in (80, 100):
            fail(errno.EINVAL)
        self.values[file] = value


class Toshiba(Driver):
    files = (END,)

    def set(self, file, value):
        self.values[file] = 80 if value < 90 else 100


class MaxOnly(Driver):
    """Such as Samsung and ASUS."""

    files = (END,)


class Msi(Driver):
    """Keeps a single number: min is always 10 below max."""

    def __init__(self, low=90, high=100):
        super().__init__(high - 10, high)

    def set(self, file, value):
        high = value + 10 if file == START else value
        if not 10 <= high <= 100:
            fail(errno.EINVAL)
        self.values = {START: high - 10, END: high}


class FakeSysfs(SysfsBackend):
    """The real backend with fake drivers: {"BAT0": Dell()}."""

    def __init__(self, folder: Path, **drivers: Driver) -> None:
        super().__init__(folder / "power", folder / "state/charge_types.json")
        self.drivers = drivers
        for name, driver in drivers.items():
            battery = folder / "power" / name
            battery.mkdir(parents=True)
            for file in driver.files:
                (battery / file).write_text("only the fake driver knows")

    def _read(self, path):
        if path.name in (START, END, TYPES):
            if path.name not in self.drivers[path.parent.name].files:
                fail(errno.ENOENT)
            return self.drivers[path.parent.name].show(path.name) + "\n"
        return super()._read(path)

    def _write(self, path, value):
        self.drivers[path.parent.name].store(path.name, value)
