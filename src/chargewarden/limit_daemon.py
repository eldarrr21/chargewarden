"""The service for laptops that keep the limit themselves, through kernel files.

It writes the levels, checks that they stay, and reports what the laptop made of them.
The limit only caps charging, so it may stay set when the service ends.
"""

import logging
import os
import signal
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chargewarden import conflicts, detect
from chargewarden.backends.base import BackendError
from chargewarden.backends.sysfs import Cap, SysfsBackend
from chargewarden.daemon import MAX_REPEATS, Daemon, suspended_seconds
from chargewarden.policy import Limits
from chargewarden.power import AllBatteries, PowerReading

log = logging.getLogger(__name__)

# Exists while a package or install.sh replaces the program.
UPDATE_MARKER = Path("/run/chargewarden-update")

NO_LIMIT = Limits(0, 100)


@dataclass(frozen=True)
class Written:
    """What was written for one battery, and what the driver reported afterwards."""

    target: Limits | None  # None: turned off
    cap: Cap | None  # None: writing failed


class LimitDaemon(Daemon):
    def __init__(
        self,
        backend: SysfsBackend,
        power: AllBatteries,
        config_path: Path,
        suspended: Callable[[], float] = suspended_seconds,
        find_conflicts: Callable[[], list[str]] = conflicts.find_conflicts,
        is_tested: Callable[[], bool] = detect.is_tested,
    ) -> None:
        super().__init__(backend, power, config_path, suspended)
        self._files = backend
        self._batteries = power
        self._written: dict[str, Written] = {}
        self._find_conflicts = find_conflicts
        self._warnings: list[str] = []
        self._tested = is_tested()

    def status(self) -> dict[str, Any]:
        """Like for the HP backend, plus what the laptop really does."""
        status = super().status()
        cap = self._cap_status() if self.enabled and not self.full else None
        return status | {
            "charging": self._charging(status, cap),
            "cap": cap,
            "has_min": all(map(self._files.has_min, self._files.batteries())),
            "warnings": self._warnings,
            "tested": self._tested,
            "report_url": detect.REPORT_URL,
        }

    def _cap_status(self) -> dict[str, Any] | None:
        """The real limits. None: not written yet."""
        caps = {
            name: written.cap
            for name, written in self._written.items()
            if written.target == self.limits and written.cap
        }
        if not caps or len(caps) < len(self._written):
            return None
        levels = self._batteries.levels()
        # If two batteries differ, the higher limit is what the user will notice.
        return {
            "min": max((cap.min for cap in caps.values() if cap.min is not None),
                       default=None),
            "max": max((cap.max for cap in caps.values() if cap.max is not None),
                       default=None),
            "batteries": [
                {"name": name, "level": levels.get(name), "min": cap.min, "max": cap.max}
                for name, cap in caps.items()
            ],
        }

    def _charging(self, status: dict[str, Any], cap: dict[str, Any] | None) -> str:
        """Whether the laptop is holding back, judged by what the battery does.

        messages.js follows the same rules, and a test compares both.
        """
        level = status["level"]
        if level is None or self.full or not self.enabled:
            return "allowed"
        low = (cap and cap["min"]) or self.limits.min
        high = (cap and cap["max"]) or self.limits.max
        if not status["on_ac"]:
            return "stopped" if level >= high else "allowed"
        holding = level > low and status["battery_status"] != "Charging"
        return "stopped" if holding else "allowed"

    def _decide_now(self, limits_changed: bool = False) -> None:
        self._finish_full(self._power.read())

    def _target(self, reading: PowerReading) -> Limits | None:
        if not self.enabled:
            return None
        if self.full or reading.level is None:
            return NO_LIMIT
        return self.limits

    def check(self) -> None:
        """Write the limits if they are new or if something else changed them."""
        reading = self._power.read()
        connected, woke_up = self._notice_changes(reading)
        self._finish_full(reading)
        target = self._target(reading)
        self._warnings = self._find_conflicts()

        names = self._files.batteries()
        self._written = {n: w for n, w in self._written.items() if n in names}
        errors = [] if names else ["no battery with a charge limit was found"]
        for name in names:
            try:
                self._check_battery(name, target, connected or woke_up)
            except BackendError as error:
                self._written[name] = Written(target, None)
                errors.append(str(error))
        self._report_error("; ".join(errors) or None)

    def _check_battery(self, name: str, target: Limits | None, fresh: bool) -> None:
        now = self._files.read(name)
        before = self._written.get(name)
        again = before is not None and before.target == target
        if again and before.cap:
            if target is None:
                return  # off: other programs may set a limit
            forgotten = fresh and now.max is None  # can't be checked
            if not forgotten and not _differs(now, before.cap, target):
                return
        if again:
            if self._repeats >= MAX_REPEATS:
                raise BackendError(f"{name}: the limit does not stay, trying again later")
            self._repeats += 1

        started = time.monotonic()
        if target is None:
            cap = self._files.remove(name)
        elif target == NO_LIMIT:
            cap = self._files.lift(name)
        else:
            cap = self._files.set_limits(name, target)
        self._written[name] = Written(target, cap)
        log.info(
            "%s: %s %s, the laptop reports %s (%.2f s)",
            name,
            "no limit" if target in (None, NO_LIMIT)
            else f"limits {target.min} to {target.max}",
            f"set again, was {_text(now)}" if again else "set",
            _text(cap),
            time.monotonic() - started,
        )

    def finish(self, signals: set[int]) -> None:
        """Ctrl+C in a terminal ends the limit. Otherwise after_stop() decides."""
        if signal.SIGINT in signals:
            remove_limits(self._files)


def _differs(now: Cap, before: Cap, target: Limits) -> bool:
    """Whether the driver now reports something else. Unreadable is no evidence."""
    for value, expected in (
        (now.min, target.min if before.min is None else before.min),
        (now.max, target.max if before.max is None else before.max),
        (now.type, before.type),
    ):
        if value is not None and value != expected:
            return True
    return False


def _text(cap: Cap) -> str:
    low, high = ("unknown" if v is None else v for v in (cap.min, cap.max))
    return f"min {low}, max {high}" + (f", {cap.type}" if cap.type else "")


def remove_limits(backend: SysfsBackend, attempts: int = 3) -> bool:
    """End the limit on every battery and restore the old charge type."""
    left = backend.batteries()
    for attempt in range(attempts):
        if attempt:
            time.sleep(0.5)
        for name in list(left):
            try:
                backend.remove(name)
                left.remove(name)
            except BackendError as error:
                log.error("could not remove the limit: %s", error)
        if not left:
            log.info("the charge limit is removed")
            return True
    return False


def after_stop(
    backend: SysfsBackend,
    result: str | None = None,
    marker: Path = UPDATE_MARKER,
    shutting_down: Callable[[], bool] | None = None,
) -> bool:
    """Called by systemd when the service has ended, for whatever reason.

    Only a normal stop by hand removes the limit.
    """
    result = result or os.environ.get("SERVICE_RESULT", "")
    if result != "success":
        reason = f"the service ended with {result or 'an unknown result'}"
    elif marker.exists():
        reason = "an update is running"
    elif (shutting_down or is_shutting_down)():
        reason = "the laptop is shutting down"
    else:
        return remove_limits(backend)
    log.info("%s, the charge limit stays set", reason)
    return True


def is_shutting_down() -> bool:
    """If systemd does not say it, assume yes: a limit that stays is harmless."""
    try:
        state = subprocess.run(
            ["/usr/bin/systemctl", "is-system-running"],
            capture_output=True, text=True, timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return True
    return state in ("", "stopping", "offline", "unknown")
