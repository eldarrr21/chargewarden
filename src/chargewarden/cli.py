"""Command line interface. Talks to the service and never touches the hardware."""

import argparse
import os
import sys
import time
from typing import Any

from chargewarden import __version__, conflicts, control, detect
from chargewarden.policy import DEFAULT_MAX, DEFAULT_MIN, MIN_GAP

SETTLE_TIMEOUT = 5.0  # seconds
SETTLE_INTERVAL = 0.25

DRAIN_NOTE = (
    "Note: min does not stop the battery from draining when unplugged. "
    "It is the level at which charging starts again."
)


WARNINGS = {
    conflicts.TLP: "TLP also sets a charge limit, and the two can overwrite each other. "
    "Remove the CHARGE_THRESH lines from the TLP settings.",
    conflicts.GNOME: "GNOME's own charge limit is also on, and the two can overwrite "
    "each other. Turn it off in Settings under Power.",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chargewarden",
        description="Limit battery charging to extend battery life.",
        epilog=DRAIN_NOTE,
    )
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="show the battery, limits and charging state")
    set_parser = commands.add_parser(
        "set",
        help="set both limits, for example: set 75 80. Turns the limit on and "
        "cancels a full charge",
        epilog=DRAIN_NOTE,
    )
    set_parser.add_argument(
        "min", type=int, help="start charging again at or below this percentage"
    )
    set_parser.add_argument(
        "max",
        type=int,
        help=f"stop charging at or above this percentage (at least min + {MIN_GAP})",
    )
    commands.add_parser("on", help="turn the limit on, with the limits set before")
    commands.add_parser(
        "off", help="turn the limit off: charge to 100%% until it is turned on again"
    )
    commands.add_parser("full", help="charge to 100%% once, then return to the limits")
    commands.add_parser(
        "reset",
        help=f"restore the default limits ({DEFAULT_MIN} and {DEFAULT_MAX}) "
        "and turn the limit on. Cancels a full charge",
    )
    return parser


def format_status(status: dict[str, Any]) -> str:
    level = "unknown" if status["level"] is None else f"{status['level']}%"
    lines = [
        f"Battery:   {level} ({status['battery_status'] or 'unknown'})",
        f"Charger:   {'connected' if status['on_ac'] else 'not connected'}",
        f"Limit:     {'on' if status['enabled'] else 'off'}",
        f"Limits:    {_describe_limits(status)}"
        + ("" if status["enabled"] else " (used when turned on)"),
        f"Charging:  {_describe_charging(status)}",
    ]
    lines += _describe_laptop(status)
    if status["config_error"]:
        lines.append(f"Problem:   {status['config_error']}; using the defaults")
    if status["error"]:
        lines.append(f"Problem:   {status['error']}")
    return "\n".join(lines)


def real_limits(status: dict[str, Any]) -> tuple[int | None, int]:
    """Min and max as the laptop uses them. Min is None if it has no such setting."""
    cap = status.get("cap") or {}
    low = cap.get("min") or status["min"]
    return low if status.get("has_min", True) else None, cap.get("max") or status["max"]


def _describe_limits(status: dict[str, Any]) -> str:
    low, high = real_limits(status)
    if low is None:
        return f"max {high}%, this laptop decides itself when to charge again"
    return f"min {low}%, max {high}%"


def _describe_laptop(status: dict[str, Any]) -> list[str]:
    """Lines that only laptops with the kernel files need."""
    lines = []
    if cap := status.get("cap"):
        wanted, real = status["max"], cap["max"]
        if real is None:
            lines.append("Note:      This laptop does not confirm the limit.")
        elif real != wanted:
            lines.append(f"Note:      {_describe_other_max(wanted, real)}")
        if len(cap["batteries"]) > 1:
            for battery in cap["batteries"]:
                level, high = (
                    "unknown" if battery[key] is None else f"{battery[key]}%"
                    for key in ("level", "max")
                )
                lines.append(f"{battery['name'] + ':':<10} {level}, max {high}")
    lines += [f"Warning:   {WARNINGS[code]}" for code in status.get("warnings", [])]
    if not status.get("tested", True):
        lines.append("Model:     not tested yet. Please report whether it works:")
        lines.append(f"           {status['report_url']}")
    return lines


def _describe_other_max(wanted: int, real: int) -> str:
    if real == 80:
        return f"Your laptop only supports 80%, not {wanted}%."
    if real == 100:
        return f"Your laptop does not support {wanted}%. It charges to 100%."
    return f"Your laptop does not support {wanted}%. It uses {real}% instead."


def _describe_charging(status: dict[str, Any]) -> str:
    low, high = real_limits(status)
    if status["full"]:
        when = "" if status["on_ac"] else " when the charger is connected"
        return f"to 100% once{when}, then back to the limits"
    if not status["on_ac"]:
        return "running on battery"
    if not status["enabled"]:
        return "allowed, no limit"
    if status["charging"] == "stopped":
        if low is None:
            return "stopped"
        return f"stopped, starts again at {low}% or below"
    if status["charging"] == "allowed":
        return f"allowed, stops at {high}%"
    return "unknown"


def wait_until_settled(status: dict[str, Any]) -> dict[str, Any]:
    """Wait until the battery status matches the mode that was just set.

    The kernel reports it with a delay. After SETTLE_TIMEOUT the last status is
    returned as it is.
    """
    deadline = time.monotonic() + SETTLE_TIMEOUT
    while not _is_settled(status) and time.monotonic() < deadline:
        time.sleep(SETTLE_INTERVAL)
        status = control.request("status")
    return status


def _is_settled(status: dict[str, Any]) -> bool:
    if status["error"] or not status["on_ac"]:
        return True
    if status["charging"] == "stopped":
        return status["battery_status"] != "Charging"
    if status["charging"] == "allowed" and status["level"] != 100:
        return status["battery_status"] != "Not charging"
    return True


def _explain(error: control.ControlError) -> str:
    """Say why the service is not running, if this laptop is the reason."""
    if isinstance(error, control.NotRunningError):
        found = detect.find_backend()
        if isinstance(found, str):
            return detect.EXPLANATIONS[found]
    return str(error)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if os.geteuid() == 0:
        print("chargewarden: run this command without sudo", file=sys.stderr)
        return 1
    arguments = {"min": args.min, "max": args.max} if args.command == "set" else {}
    try:
        status = control.request(args.command, **arguments)
        already_full = args.command == "full" and not status["full"]
        if args.command != "status":
            # The service answers before the firmware call. The next answer comes
            # after it and includes any error.
            status = control.request("status")
            status = wait_until_settled(status)
    except control.ControlError as error:
        print(f"chargewarden: {_explain(error)}", file=sys.stderr)
        return 1
    if already_full:
        print("The battery is already full.")
    print(format_status(status))
    if args.command == "set":
        print(f"\n{DRAIN_NOTE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
