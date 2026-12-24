"""Load, validate and save the config file."""

import os
import tempfile
import tomllib
from pathlib import Path

from chargewarden.policy import Limits

CONFIG_PATH = Path("/etc/chargewarden/config.toml")

_TEMPLATE = """\
# ChargeWarden settings, in percent. min must be at least 5 below max.
# After editing by hand: sudo systemctl restart chargewarden

# Start charging again at or below this level.
# This does NOT stop the battery from draining when unplugged.
min = {min}

# Stop charging at or above this level.
max = {max}
"""


class ConfigError(Exception):
    """The config file is unreadable or invalid."""


def load(path: Path = CONFIG_PATH) -> Limits:
    """Read the limits. A missing file or key means the default."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Limits()
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(f"cannot read {path}: {error}") from error
    if unknown := data.keys() - {"min", "max"}:
        raise ConfigError(f"unknown setting in {path}: {', '.join(sorted(unknown))}")
    try:
        return Limits(**data)
    except ValueError as error:
        raise ConfigError(f"invalid setting in {path}: {error}") from error


def save(limits: Limits, path: Path = CONFIG_PATH) -> None:
    """Replace the file in one step, so a crash can't leave half a file."""
    path.parent.mkdir(exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(_TEMPLATE.format(min=limits.min, max=limits.max))
            file.flush()
            os.fchmod(file.fileno(), 0o644)
            os.fsync(file.fileno())
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
