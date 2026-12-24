"""The service: the only part of ChargeWarden that touches the hardware."""

import argparse
import logging
import os
import select
import signal
import socket
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from chargewarden import config, control
from chargewarden.backends.base import Backend, BackendError
from chargewarden.backends.hp_acpi import HpAcpiBackend
from chargewarden.policy import (
    Action,
    ChargeMode,
    Limits,
    decide,
    full_charge_done,
    resolve,
)
from chargewarden.power import PowerSupply
from chargewarden.uevents import PowerEvents

log = logging.getLogger(__name__)

CHECK_INTERVAL = 25.0  # seconds
FOLLOW_UP_DELAYS = (2.0, 5.0)  # seconds after the charger was connected
MAX_REPEATS = 10  # writes of an unchanged mode between two regular checks
EXIT_UNSUPPORTED = 3  # the systemd unit does not restart after this one


def suspended_seconds() -> float:
    """Total time spent asleep since boot. It only grows during sleep."""
    return time.clock_gettime(time.CLOCK_BOOTTIME) - time.clock_gettime(
        time.CLOCK_MONOTONIC
    )


class Daemon:
    def __init__(
        self,
        backend: Backend,
        power: PowerSupply,
        config_path: Path,
        suspended: Callable[[], float] = suspended_seconds,
    ) -> None:
        self.limits, self.config_error = load_limits(config_path)
        self.full = False  # one-time charge to 100 percent requested
        self._config_path = config_path
        self._backend = backend
        self._power = power
        self._suspended = suspended
        self._slept = suspended()
        self._was_on_ac: bool | None = None  # None: not checked yet
        self._follow_ups: list[float] = []  # times of extra checks
        self._repeats = 0
        self._wanted: ChargeMode | None = None  # remembered for KEEP
        self._applied: ChargeMode | None = None  # None: must be applied (again)
        self._last_error: str | None = None

    def status(self) -> dict[str, Any]:
        """The current state for clients. Makes no firmware call."""
        reading = self._power.read()
        return {
            "level": reading.level,
            "on_ac": reading.on_ac,
            "battery_status": reading.status,
            "min": self.limits.min,
            "max": self.limits.max,
            "full": self.full,
            "charging": self._wanted.value if self._wanted else None,
            "error": self._last_error,
            "config_error": self.config_error,
        }

    def set_limits(self, limits: Limits) -> None:
        """Save and use new limits, and cancel a full charge.

        If saving fails, nothing changes.

        Below the new max, changed limits allow charging right away instead of
        keeping an earlier stop until the level drops to min.
        """
        config.save(limits, self._config_path)
        if self.full:
            log.info("full charge cancelled")
            self.full = False
        if limits != self.limits:
            log.info("limits changed to %d to %d", limits.min, limits.max)
            level = self._power.read().level
            if level is not None and level < limits.max:
                self._wanted = ChargeMode.ALLOWED  # what KEEP will now keep
        self.limits = limits
        self.config_error = None
        self.check()

    def start_full(self) -> None:
        self.full = True
        self.check()

    def reset(self) -> None:
        """Back to the default limits, without a full charge."""
        self.set_limits(Limits())

    def check(self) -> None:
        """Read everything once and correct the hardware if needed."""
        reading = self._power.read()

        slept = self._suspended()
        woke_up = slept - self._slept > 1
        self._slept = slept
        if woke_up:
            log.info("woke up from sleep")

        connected = reading.on_ac and self._was_on_ac is False
        if self._was_on_ac is not None and reading.on_ac != self._was_on_ac:
            log.info("charger %s", "connected" if connected else "disconnected")
        self._was_on_ac = reading.on_ac
        # The firmware may forget the mode at these moments, also a bit later.
        fresh_start = connected or woke_up
        if fresh_start:
            now = time.monotonic()
            self._follow_ups = [now + delay for delay in FOLLOW_UP_DELAYS]

        if self.full and full_charge_done(reading.level, reading.status):
            log.info("full charge finished, returning to the limits")
            self.full = False

        action = decide(reading.level, reading.on_ac, self.limits)
        if not reading.on_ac and action is Action.KEEP:
            return
        if self.full:
            action = Action.ALLOW

        try:
            reported = self._backend.get_status().mode
            error = None
        except BackendError as failure:
            reported = None
            error = str(failure)

        wanted = resolve(action, self._wanted, reported)
        again = wanted is self._wanted
        if not again:
            log.info("battery at %s%%: charging %s", reading.level, wanted.value)
        self._wanted = wanted

        # Writing can cause a battery event, which leads back here. So write only
        # if the firmware reports another mode, or once if its mode is unclear.
        if fresh_start:
            needed = True
        elif reported is None:
            needed = self._applied is not wanted
        else:
            needed = reported is not wanted

        if needed and again:
            if self._repeats >= MAX_REPEATS:
                needed = False
                error = "the firmware does not keep the mode, trying again later"
            self._repeats += 1
        if needed:
            self._applied = None
            try:
                self._backend.apply(wanted)
                self._applied = wanted
                if again:
                    seen = reported.value if reported else "no clear mode"
                    reason = "charger connected, " if connected else ""
                    reason += "woke up, " if woke_up else ""
                    log.info(
                        "charging %s applied again (%sfirmware reported: %s)",
                        wanted.value,
                        reason,
                        seen,
                    )
            except BackendError as failure:
                error = str(failure)
        self._report_error(error)

    def run(
        self,
        signal_fd: int,
        listener: socket.socket,
        events: PowerEvents | None = None,
    ) -> None:
        """Work until a stop signal. Always ends with charging allowed.

        `signal_fd` delivers signal numbers as bytes. SIGUSR1 means check now,
        everything else means stop.
        Without `events`, changes are only noticed by the regular check.
        """
        try:
            self.check()
            notify("READY=1")
            next_regular = time.monotonic() + CHECK_INTERVAL
            while True:
                deadline = min([next_regular, *self._follow_ups])
                sources = [signal_fd, listener] + ([events] if events else [])
                timeout = max(0.0, deadline - time.monotonic())
                ready = select.select(sources, [], [], timeout)[0]
                check_now = False
                if signal_fd in ready:
                    if set(os.read(signal_fd, 64)) != {signal.SIGUSR1}:
                        return
                    check_now = True
                if events in ready:
                    try:
                        check_now = events.drain()
                    except OSError as error:
                        log.warning("charger events stopped working: %s", error)
                        events = None
                if listener in ready:
                    control.serve_one(listener, self)

                # Deadlines are checked separately, so clients and events can't
                # delay them.
                now = time.monotonic()
                if any(due <= now for due in self._follow_ups):
                    self._follow_ups = [due for due in self._follow_ups if due > now]
                    check_now = True
                if now >= next_regular:
                    next_regular = now + CHECK_INTERVAL
                    self._repeats = 0
                    check_now = True
                    notify("WATCHDOG=1")
                if check_now:
                    self.check()
        finally:
            notify("STOPPING=1")
            release(self._backend)

    def _report_error(self, error: str | None) -> None:
        """Log a lasting problem once, not on every check."""
        if error != self._last_error:
            if error:
                log.error("%s", error)
            else:
                log.info("the hardware responds again")
        self._last_error = error


def release(backend: Backend, attempts: int = 3) -> bool:
    """Allow charging, whatever happened before."""
    for attempt in range(attempts):
        if attempt:
            time.sleep(0.5)
        try:
            backend.apply(ChargeMode.ALLOWED)
            log.info("charging allowed, limits are no longer active")
            return True
        except BackendError as error:
            log.error("could not allow charging: %s", error)
    return False


def notify(message: str) -> None:
    """Send a message to systemd. Does nothing when not started by systemd."""
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(message.encode(), address)
    except OSError as error:
        log.warning("could not notify systemd: %s", error)


def load_limits(path: Path) -> tuple[Limits, str | None]:
    """Return the limits and the error, if any.

    A broken config must not leave the battery without limits.
    """
    try:
        return config.load(path), None
    except config.ConfigError as error:
        limits = Limits()
        log.error("%s; using %d to %d instead", error, limits.min, limits.max)
        return limits, str(error)


def open_events() -> PowerEvents | None:
    try:
        return PowerEvents.open()
    except OSError as error:
        log.warning(
            "no charger events (%s), checking every %d seconds", error, CHECK_INTERVAL
        )
        return None


def serve(
    backend: Backend,
    power: PowerSupply,
    config_path: Path,
    socket_path: Path,
    events: PowerEvents | None,
) -> int:
    """Run until SIGTERM or SIGINT."""
    signal_fd, wakeup_fd = os.pipe()
    os.set_blocking(wakeup_fd, False)
    signal.set_wakeup_fd(wakeup_fd)
    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGUSR1):
        # The handler does nothing: Python writes the number to wakeup_fd.
        signal.signal(number, lambda *_: None)

    daemon = Daemon(backend, power, config_path)
    limits = daemon.limits
    log.info("using %s, limits %d to %d", backend.name, limits.min, limits.max)
    with control.listen(socket_path) as listener:
        daemon.run(signal_fd, listener, events)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="chargewarden-daemon")
    parser.add_argument(
        "--release", action="store_true", help="allow charging, then exit"
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    backend = HpAcpiBackend()
    if not backend.is_supported():
        log.error("this laptop is not supported, or acpi_call is not loaded")
        return EXIT_UNSUPPORTED
    if args.release:
        return 0 if release(backend) else 1
    return serve(
        backend,
        PowerSupply(),
        config.CONFIG_PATH,
        control.SOCKET_PATH,
        open_events(),
    )


if __name__ == "__main__":
    sys.exit(main())
