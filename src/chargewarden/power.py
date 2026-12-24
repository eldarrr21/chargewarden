"""Read battery level and charger state from the standard kernel files."""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class PowerReading:
    level: int | None  # percent, None if unreadable
    on_ac: bool
    status: str | None  # as the kernel writes it, such as "Charging"


class PowerSupply:
    def __init__(self, root: Path = Path("/sys/class/power_supply")) -> None:
        self._root = root

    def read(self) -> PowerReading:
        """Read the current state. Never raises: what can't be read is None."""
        try:
            supplies = sorted(self._root.iterdir())
        except OSError:
            supplies = []
        # Scope "Device" is the battery of a mouse, headset and so on.
        supplies = [s for s in supplies if _read(s / "scope") != "Device"]
        # Only the first battery is used: no supported laptop has two.
        battery = next((s for s in supplies if _read(s / "type") == "Battery"), None)
        level = status = None
        if battery is not None:
            status = _read(battery / "status")
            try:
                level = int(_read(battery / "capacity") or "")
            except ValueError:
                pass
        online = [
            value
            for s in supplies
            if _read(s / "type") != "Battery" and (value := _read(s / "online"))
        ]
        if online:
            on_ac = any(value != "0" for value in online)
        else:
            on_ac = status != "Discharging"
        return PowerReading(level, on_ac, status)


def _read(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except (OSError, UnicodeDecodeError):
        return None
