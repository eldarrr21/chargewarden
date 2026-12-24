"""Backend for the standard kernel files: the laptop itself keeps the limit.

Unlike the HP backend this one never blocks charging. It only sets the level at which
the laptop stops, so a limit that stays set can't leave the battery empty.
"""

import errno
import json
import logging
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from chargewarden.backends.base import BackendError
from chargewarden.policy import MIN_GAP, Limits

log = logging.getLogger(__name__)

STATE_PATH = Path("/var/lib/chargewarden/charge_types.json")

# The value that nearly every driver with only a few values accepts, next to 100.
FALLBACK_MAX = 80
# Used without a limit if the driver does not accept 0 as the start level.
HIGHEST_MIN = 95

_START = "charge_control_start_threshold"
_END = "charge_control_end_threshold"
_TYPES = "charge_types"
_CUSTOM = "Custom"  # the charge type in which Dell laptops use the two levels
_REFUSED = (errno.EINVAL, errno.ERANGE)


@dataclass(frozen=True)
class Cap:
    """What the driver reports for one battery. None: no such file or unreadable."""

    min: int | None
    max: int | None
    type: str | None = None


class SysfsBackend:
    name = "sysfs"

    def __init__(
        self,
        root: Path = Path("/sys/class/power_supply"),
        state_path: Path = STATE_PATH,
    ) -> None:
        self._root = root
        self._state_path = state_path

    def is_supported(self) -> bool:
        return bool(self.batteries())

    def batteries(self) -> list[str]:
        """The names of all batteries with a limit. Never raises."""
        try:
            supplies = sorted(self._root.iterdir())
        except OSError:
            return []
        return [
            supply.name
            for supply in supplies
            if (supply / _END).exists() and self._text(supply / "scope") != "Device"
        ]

    def has_min(self, name: str) -> bool:
        return (self._root / name / _START).exists()

    def read(self, name: str) -> Cap:
        """What the driver reports now. Never raises."""
        battery = self._root / name
        # No driver stops at 0 percent. LG reports it for "unknown".
        return Cap(
            self._number(battery / _START),
            self._number(battery / _END) or None,
            self._types(name)[1],
        )

    def set_limits(self, name: str, limits: Limits) -> Cap:
        """Write the limits if needed. Returns what the driver made of them.

        Raises BackendError.
        """
        now = self.read(name)
        if now.max != limits.max or (self.has_min(name) and now.min != limits.min):
            self._write_levels(name, limits, now)
        self._use_custom_type(name)
        return self.read(name)

    def lift(self, name: str) -> Cap:
        """Let the battery charge to 100 percent. Raises BackendError."""
        now = self.read(name)
        starts_late = now.min is not None and 0 < now.min < HIGHEST_MIN
        if now.max != 100 or starts_late:
            # 0 and 100 are the defaults of most drivers.
            self._write_levels(name, Limits(0, 100), now)
            now = self.read(name)
            if now.min is not None and 0 < now.min < HIGHEST_MIN:
                # The driver raised the 0, and the battery would only be charged
                # below that level.
                self._write_levels(name, Limits(HIGHEST_MIN, 100), now)
        return self.read(name)

    def remove(self, name: str) -> Cap:
        """Lift the limit and restore the charge type from before ChargeWarden."""
        try:
            if self.read(name).max != 100 or name in self._saved_types():
                self.lift(name)
        finally:
            self._restore_type(name)
        return self.read(name)

    # Levels

    def _write_levels(self, name: str, limits: Limits, now: Cap) -> None:
        """Write both levels in an order that the drivers accept.

        ThinkPads refuse a min above max. Dell silently moves the value that is
        written if it is less than 5 away from the other one.
        """
        low, high = limits.min, limits.max
        has_min = self.has_min(name)
        min_error: OSError | None = None

        def put_min() -> None:
            nonlocal min_error
            min_error = None
            if has_min:
                try:
                    self._write(self._root / name / _START, str(low))
                except OSError as error:
                    min_error = error

        def put_max() -> None:
            nonlocal low, high
            path = self._root / name / _END
            try:
                try:
                    self._write(path, str(high))
                except OSError as error:
                    if error.errno not in _REFUSED:
                        raise
                    # Perhaps only because of a min that could not be read.
                    if has_min:
                        put_min()
                        try:
                            self._write(path, str(high))
                            return
                        except OSError as second:
                            if second.errno not in _REFUSED:
                                raise
                    if high in (FALLBACK_MAX, 100):
                        raise
                    log.info(
                        "%s refuses a limit of %d%%, trying %d%%",
                        name, high, FALLBACK_MAX,
                    )
                    high = FALLBACK_MAX
                    low = min(low, high - MIN_GAP)
                    self._write(path, str(high))
            except OSError as error:
                raise BackendError(
                    f"{name}: a limit of {high}% can't be set: {error.strerror}"
                ) from error

        if now.min is None or high - now.min >= MIN_GAP:
            put_max()
            put_min()
        else:
            put_min()
            put_max()

        after = self.read(name)
        if after.max not in (None, high) or (has_min and after.min not in (None, low)):
            # Some drivers adjust one value to the other, or keep both in one place
            # (MSI). Max is the one that counts, so it has the last word.
            put_min()
            if self.read(name).max not in (None, high):
                put_max()
        if min_error and min_error.errno not in _REFUSED:
            raise BackendError(
                f"{name}: the start level can't be set: {min_error.strerror}"
            )

    # Charge type

    def _types(self, name: str) -> tuple[list[str], str | None]:
        """All charge types and the active one, from "Fast [Standard] Custom"."""
        text = self._text(self._root / name / _TYPES) or ""
        active = re.search(r"\[(.+?)\]", text)
        return re.findall(r"[^\s\[\]]+", text), active[1] if active else None

    def _use_custom_type(self, name: str) -> None:
        path = self._root / name / _TYPES
        if not path.exists():
            return
        options, active = self._types(name)
        if active is None:
            raise BackendError(f"{name}: the charge type can't be read")
        if _CUSTOM not in options or active == _CUSTOM:
            return
        saved = self._saved_types()
        try:
            # First on disk, so that it can also be restored after a crash.
            if name not in saved:
                self._save_types(saved | {name: active})
            self._write(path, _CUSTOM)
        except OSError as error:
            raise BackendError(
                f"{name}: the charge type can't be changed: {error.strerror}"
            ) from error
        log.info("%s: charge type changed from %s to %s", name, active, _CUSTOM)

    def _restore_type(self, name: str) -> None:
        saved = self._saved_types()
        if name not in saved:
            return
        try:
            self._write(self._root / name / _TYPES, saved[name])
            log.info("%s: charge type %s restored", name, saved[name])
            del saved[name]
            self._save_types(saved)
        except OSError as error:
            raise BackendError(
                f"{name}: the charge type can't be restored: {error.strerror}"
            ) from error

    def _saved_types(self) -> dict[str, str]:
        try:
            data = json.loads(self._state_path.read_text())
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {key: value for key, value in data.items() if isinstance(value, str)}

    def _save_types(self, types: dict[str, str]) -> None:
        if not types:
            self._state_path.unlink(missing_ok=True)
            return
        folder = self._state_path.parent
        folder.mkdir(exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".charge_types.")
        try:
            with os.fdopen(fd, "w") as file:
                json.dump(types, file)
                file.flush()
                os.fsync(file.fileno())
            os.replace(tmp, self._state_path)
        except BaseException:
            os.unlink(tmp)
            raise
        directory = os.open(folder, os.O_RDONLY | os.O_CLOEXEC)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    # Files. The tests replace these two to act like the real drivers.

    def _read(self, path: Path) -> str:
        return path.read_text()

    def _write(self, path: Path, value: str) -> None:
        # No O_CREAT. One write is one change, so it must not be split.
        fd = os.open(path, os.O_WRONLY | os.O_TRUNC | os.O_CLOEXEC)
        try:
            os.write(fd, value.encode())
        finally:
            os.close(fd)

    def _text(self, path: Path) -> str | None:
        try:
            return self._read(path).strip()
        except (OSError, UnicodeDecodeError):
            return None

    def _number(self, path: Path) -> int | None:
        try:
            value = int(self._text(path) or "")
        except ValueError:
            return None
        return value if 0 <= value <= 100 else None
