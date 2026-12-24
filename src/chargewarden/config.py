"""Load, validate and save the config file."""

import os
import tempfile
import tomllib
from dataclasses import dataclass, field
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

# false: no limit, the battery charges to 100 percent.
enabled = {enabled}
"""


class ConfigError(Exception):
    """The config file is unreadable or invalid."""


@dataclass(frozen=True)
class Settings:
    limits: Limits = field(default_factory=Limits)
    enabled: bool = True  # when False, the limits are only remembered


def load(path: Path = CONFIG_PATH) -> Settings:
    """Read the settings. A missing file or key means the default."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Settings()
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(f"cannot read {path}: {error}") from error
    if unknown := data.keys() - {"min", "max", "enabled"}:
        raise ConfigError(f"unknown setting in {path}: {', '.join(sorted(unknown))}")
    enabled = data.pop("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError(
            f"invalid setting in {path}: enabled must be true or false, got {enabled!r}"
        )
    try:
        return Settings(Limits(**data), enabled)
    except ValueError as error:
        raise ConfigError(f"invalid setting in {path}: {error}") from error


def save(settings: Settings, path: Path = CONFIG_PATH) -> None:
    """Replace the file in one step, so a crash can't leave half a file."""
    path.parent.mkdir(exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            limits = settings.limits
            enabled = "true" if settings.enabled else "false"
            file.write(
                _TEMPLATE.format(min=limits.min, max=limits.max, enabled=enabled)
            )
            file.flush()
            os.fchmod(file.fileno(), 0o644)
            os.fsync(file.fileno())
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
