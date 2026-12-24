"""Notice other programs that set a charge limit. Only reads, never changes them."""

import re
from pathlib import Path

TLP = "tlp"
GNOME = "gnome"

_TLP_SETTING = re.compile(r'\s*(\w+)\s*=\s*"?([^"#\s]*)')
_TLP_LIMIT = re.compile(r"(START|STOP)_CHARGE_THRESH_BAT\w+")


def find_conflicts(root: Path = Path("/")) -> list[str]:
    """Return TLP and GNOME, if their charge limit is turned on."""
    found = []
    if _tlp_sets_a_limit(root):
        found.append(TLP)
    # Written by UPower for "Preserve Battery Health" in the GNOME settings.
    if _read(root / "var/lib/upower/charging-threshold-status").strip() == "1":
        found.append(GNOME)
    return found


def _tlp_sets_a_limit(root: Path) -> bool:
    if not (root / "etc/systemd/system/multi-user.target.wants/tlp.service").is_symlink():
        return False
    settings: dict[str, str] = {}
    try:
        extra = sorted((root / "etc/tlp.d").glob("*.conf"))
    except OSError:
        extra = []
    for file in [*extra, root / "etc/tlp.conf"]:  # the last one wins, as in TLP
        for line in _read(file).splitlines():
            if match := _TLP_SETTING.match(line):
                settings[match[1]] = match[2]
    if settings.get("TLP_ENABLE") == "0":
        return False
    return any(value and _TLP_LIMIT.fullmatch(key) for key, value in settings.items())


def _read(path: Path) -> str:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return ""
