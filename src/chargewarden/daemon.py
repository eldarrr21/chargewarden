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

from chargewarden import config, control, detect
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
from chargewarden.power import AllBatteries, PowerReading, PowerSupply
from chargewarden.uevents import PowerEvents

log = logging.getLogger(__name__)

CHECK_INTERVAL = 25.0  # seconds
FOLLOW_UP_DELAYS = (2.0, 5.0)  # seconds after the charger was connected
MAX_REPEATS = 10  # writes of an unchanged mode between two regular checks
# The systemd unit skips the service with these two, without calling it failed.
EXIT_UNSUPPORTED = 3
EXIT_NO_DRIVER = 4
EXIT_CODES = {
    detect.UNSUPPORTED: EXIT_UNSUPPORTED,
    detect.NO_DRIVER: EXIT_NO_DRIVER,
}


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
        self.settings, self.config_error = load_settings(config_path)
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
        self._checked: ChargeMode | None = None  # wanted at the last check
        self._applied: ChargeMode | None = None  # None: must be applied (again)
        self._last_error: str | None = None

    @property
    def limits(self) -> Limits:
        return self.settings.limits

    @property
    def enabled(self) -> bool:
        return self.settings.enabled

    def status(self) -> dict[str, Any]:
        """The current state for clients. Makes no firmware call."""
        reading = self._power.read()
        return {
            "level": reading.level,
            "on_ac": reading.on_ac,
            "battery_status": reading.status,
            "min": self.limits.min,
            "max": self.limits.max,
            "enabled": self.enabled,
            "full": self.full,
            "charging": self._wanted.value if self._wanted else None,
            "error": self._last_error,
            "config_error": self.config_error,
        }

    # The methods below only save and decide, so that clients get a quick answer. The
    # caller must run check() afterwards, which makes the slow firmware calls.
    # If saving fails, nothing changes.

    def set_limits(self, limits: Limits) -> None:
        """Use new limits, turn the limit on and cancel a full charge.

        Below the new max, changed limits allow charging right away instead of
        keeping an earlier stop until the level drops to min.
        """
        changed = limits != self.limits
        self._save(config.Settings(limits))
        self._cancel_full()
        if changed:
            log.info("limits changed to %d to %d", limits.min, limits.max)
        self._decide_now(changed)

    def set_enabled(self, enabled: bool) -> None:
        """Turn the limit on or off and cancel a full charge. Keeps the limits."""
        self._save(config.Settings(self.limits, enabled))
        self._cancel_full()
        self._decide_now()

    def start_full(self) -> None:
        """Charge to 100 percent once. Afterwards the limit is on."""
        if not self.enabled:
            self._save(config.Settings(self.limits))
        self.full = True
        self._decide_now()

    def reset(self) -> None:
        """Back to the default limits, without a full charge."""
        self.set_limits(Limits())

    def _save(self, settings: config.Settings) -> None:
        config.save(settings, self._config_path)
        if settings.enabled != self.enabled:
            log.info("limit turned %s", "on" if settings.enabled else "off")
        self.settings = settings
        self.config_error = None

    def _cancel_full(self) -> None:
        if self.full:
            log.info("full charge cancelled")
            self.full = False

    def _decide_now(self, limits_changed: bool = False) -> None:
        """Decide after a change of the settings. Makes no firmware call."""
        reading = self._power.read()
        self._finish_full(reading)
        action = self._action(reading)
        level = reading.level
        if action is not Action.KEEP:
            self._want(resolve(action, None, None), level)
        elif limits_changed and level is not None and level < self.limits.max:
            self._want(ChargeMode.ALLOWED, level)  # what KEEP will now keep

    def _action(self, reading: PowerReading) -> Action:
        if self.full or not self.enabled:
            return Action.ALLOW
        return decide(reading.level, reading.on_ac, self.limits)

    def _finish_full(self, reading: PowerReading) -> None:
        if self.full and full_charge_done(reading.level, reading.status):
            log.info("full charge finished, returning to the limits")
            self.full = False

    def _want(self, mode: ChargeMode, level: int | None) -> None:
        if mode is not self._wanted:
            log.info("battery at %s%%: charging %s", level, mode.value)
        self._wanted = mode

    def check(self) -> None:
        """Read everything once and correct the hardware if needed."""
        reading = self._power.read()
        connected, woke_up = self._notice_changes(reading)
        fresh_start = connected or woke_up

        self._finish_full(reading)
        action = decide(reading.level, reading.on_ac, self.limits)
        if not reading.on_ac and action is Action.KEEP:
            return  # the mode is written when the charger is connected
        action = self._action(reading)

        try:
            reported = self._backend.get_status().mode
            error = None
        except BackendError as failure:
            reported = None
            error = str(failure)

        wanted = resolve(action, self._wanted, reported)
        self._want(wanted, reading.level)
        again = wanted is self._checked
        self._checked = wanted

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
            started = time.monotonic()
            try:
                self._backend.apply(wanted)
                self._applied = wanted
                log.info("firmware call took %.2f s", time.monotonic() - started)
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

    def _notice_changes(self, reading: PowerReading) -> tuple[bool, bool]:
        """Whether the charger was just connected, and whether the laptop slept."""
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
        if connected or woke_up:
            now = time.monotonic()
            self._follow_ups = [now + delay for delay in FOLLOW_UP_DELAYS]
        return connected, woke_up

    def run(
        self,
        signal_fd: int,
        listener: socket.socket,
        events: PowerEvents | None = None,
    ) -> None:
        """Work until a stop signal, then finish().

        `signal_fd` delivers signal numbers as bytes. SIGUSR1 means check now,
        everything else means stop.
        Without `events`, changes are only noticed by the regular check.
        """
        received: set[int] = set()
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
                    received = set(os.read(signal_fd, 64))
                    if received != {signal.SIGUSR1}:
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
            self.finish(received)

    def finish(self, _signals: set[int]) -> None:
        """The last step, also after an error: always end with charging allowed."""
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


def load_settings(path: Path) -> tuple[config.Settings, str | None]:
    """Return the settings and the error, if any.

    A broken config must not leave the battery without limits.
    """
    try:
        return config.load(path), None
    except config.ConfigError as error:
        settings = config.Settings()
        limits = settings.limits
        log.error("%s; using %d to %d instead", error, limits.min, limits.max)
        return settings, str(error)


def open_events() -> PowerEvents | None:
    try:
        return PowerEvents.open()
    except OSError as error:
        log.warning(
            "no charger events (%s), checking every %d seconds", error, CHECK_INTERVAL
        )
        return None


def serve(
    daemon: Daemon,
    name: str,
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

    limits = daemon.limits
    state = "on" if daemon.enabled else "off"
    log.info("using %s, limits %d to %d, %s", name, limits.min, limits.max, state)
    with control.listen(socket_path) as listener:
        daemon.run(signal_fd, listener, events)
    return 0


def main(argv: list[str] | None = None) -> int:
    # Here because limit_daemon.py builds on this file.
    from chargewarden.limit_daemon import LimitDaemon, after_stop, remove_limits

    parser = argparse.ArgumentParser(prog="chargewarden-daemon")
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--check", action="store_true", help="only tell whether this laptop is supported"
    )
    action.add_argument(
        "--release", action="store_true", help="end every limit, then exit"
    )
    action.add_argument(
        "--after-stop",
        action="store_true",
        help="for systemd: end the limit, unless it is safe and better to keep it",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    backend = detect.find_backend()
    if args.check and backend == detect.UNSUPPORTED:
        detect.wait_for_drivers()
        backend = detect.find_backend()
    if isinstance(backend, str):
        if args.after_stop or (args.release and backend == detect.UNSUPPORTED):
            return 0  # there was never a limit
        print(f"chargewarden: {detect.EXPLANATIONS[backend]}", file=sys.stderr)
        return EXIT_CODES[backend]
    if args.check:
        return 0

    if isinstance(backend, HpAcpiBackend):
        if args.release or args.after_stop:
            return 0 if release(backend) else 1
        daemon = Daemon(backend, PowerSupply(), config.CONFIG_PATH)
    else:
        if args.after_stop:
            return 0 if after_stop(backend) else 1
        if args.release:
            return 0 if remove_limits(backend) else 1
        daemon = LimitDaemon(backend, AllBatteries(), config.CONFIG_PATH)
    return serve(daemon, backend.name, control.SOCKET_PATH, open_events())


if __name__ == "__main__":
    sys.exit(main())
