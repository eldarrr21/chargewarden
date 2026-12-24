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
        supplies = self._supplies()
        # Only the first battery: the HP laptop has no second one.
        battery = next((s for s in supplies if _read(s / "type") == "Battery"), None)
        level = status = None
        if battery is not None:
            status = _read(battery / "status")
            level = _number(battery / "capacity")
        return PowerReading(level, self._on_ac(supplies, status), status)

    def _supplies(self) -> list[Path]:
        try:
            supplies = sorted(self._root.iterdir())
        except OSError:
            return []
        # Scope "Device" is the battery of a mouse, headset and so on.
        return [s for s in supplies if _read(s / "scope") != "Device"]

    @staticmethod
    def _on_ac(supplies: list[Path], status: str | None) -> bool:
        online = [
            value
            for s in supplies
            if _read(s / "type") != "Battery" and (value := _read(s / "online"))
        ]
        if online:
            return any(value != "0" for value in online)
        return status != "Discharging"


class AllBatteries(PowerSupply):
    """Reads several batteries as if they were a single one."""

    def read(self) -> PowerReading:
        supplies = self._supplies()
        batteries = [s for s in supplies if _read(s / "type") == "Battery"]
        batteries = [b for b in batteries if _read(b / "present") != "0"]
        levels = {b: _number(b / "capacity") for b in batteries}
        known = {b: level for b, level in levels.items() if level is not None}
        level = None
        if known:
            sizes = {
                b: _number(b / "energy_full") or _number(b / "charge_full")
                for b in known
            }
            if not all(sizes.values()):
                sizes = dict.fromkeys(known, 1)
            # Rounded down: 100 only if every battery is full.
            level = sum(known[b] * sizes[b] for b in known) // sum(sizes.values())
        states = {_read(b / "status") for b in batteries}
        if len(states) == 1:
            status = states.pop()
        else:
            # Laptops charge or drain one battery after the other.
            active = [s for s in ("Charging", "Discharging") if s in states]
            status = active[0] if active else ("Not charging" if states else None)
        return PowerReading(level, self._on_ac(supplies, status), status)

    def levels(self) -> dict[str, int | None]:
        """The level of each battery by its name."""
        return {
            s.name: _number(s / "capacity")
            for s in self._supplies()
            if _read(s / "type") == "Battery"
        }


def _number(path: Path) -> int | None:
    try:
        return int(_read(path) or "")
    except ValueError:
        return None


def _read(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except (OSError, UnicodeDecodeError):
        return None
