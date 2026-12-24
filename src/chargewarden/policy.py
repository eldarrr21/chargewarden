"""Pure decision logic: no files, no hardware, no clock."""

from dataclasses import dataclass
from enum import Enum

DEFAULT_MIN = 75
DEFAULT_MAX = 80
MIN_GAP = 5


class ChargeMode(Enum):
    """What the hardware is set to do."""

    ALLOWED = "allowed"
    STOPPED = "stopped"


class Action(Enum):
    """What the policy wants to happen now."""

    ALLOW = "allow"
    STOP = "stop"
    KEEP = "keep"


@dataclass(frozen=True)
class Limits:
    """Charge limits in percent. Invalid limits cannot be constructed."""

    min: int = DEFAULT_MIN
    max: int = DEFAULT_MAX

    def __post_init__(self) -> None:
        for name, value in (("min", self.min), ("max", self.max)):
            # bool is a subclass of int, but `min = true` is a config mistake.
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{name} must be a whole number, got {value!r}")
            if not 0 <= value <= 100:
                raise ValueError(f"{name} must be between 0 and 100, got {value}")
        if self.min > self.max - MIN_GAP:
            raise ValueError(
                f"min must be at least {MIN_GAP} below max, "
                f"got min {self.min} and max {self.max}"
            )


def decide(level: int | None, on_ac: bool, limits: Limits) -> Action:
    """Decide what to do for a battery level in percent.

    `level` is None when it could not be read. That, or an impossible value,
    always allows charging, so a broken sensor can't leave the battery empty.
    """
    if level is None or not 0 <= level <= 100:
        return Action.ALLOW
    if not on_ac:
        return Action.KEEP
    if level >= limits.max:
        return Action.STOP
    if level <= limits.min:
        return Action.ALLOW
    return Action.KEEP


def full_charge_done(level: int | None, status: str | None) -> bool:
    """Whether a one-time charge to 100 percent has finished.

    Worn batteries may report "Full" just below 100. A "Full" far below that is
    not trusted, because some laptops say it when a charge limit is reached.
    """
    if level is None:
        return False
    return level == 100 or (status == "Full" and 95 <= level < 100)


def resolve(
    action: Action,
    remembered: ChargeMode | None,
    reported: ChargeMode | None,
) -> ChargeMode:
    """Turn an action into the mode the hardware should be in.

    KEEP uses the remembered mode. Without one (just started) it uses the mode
    the firmware reports, and if that is unknown too, charging is allowed.
    """
    if action is Action.ALLOW:
        return ChargeMode.ALLOWED
    if action is Action.STOP:
        return ChargeMode.STOPPED
    return remembered or reported or ChargeMode.ALLOWED
