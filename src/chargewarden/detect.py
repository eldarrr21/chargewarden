"""Find out how the battery of this laptop can be limited. Only reads."""

import time
from pathlib import Path

from chargewarden.backends.hp_acpi import HpAcpiBackend
from chargewarden.backends.sysfs import SysfsBackend

UNSUPPORTED = "unsupported"
NO_DRIVER = "no-driver"  # the HP backend without /proc/acpi/call

REPORT_URL = (
    "https://github.com/eldarrr21/chargewarden/issues/new?template=new-laptop.yml"
)

EXPLANATIONS = {
    UNSUPPORTED: (
        "ChargeWarden can't limit the battery of this laptop: it has no file for a "
        "charge limit, and its model is not on the list. The battery charges as "
        f"usual. Please report your laptop: {REPORT_URL}"
    ),
    NO_DRIVER: (
        "This laptop needs the acpi_call driver, which is missing. Install it with: "
        "sudo apt install acpi-call-dkms && sudo systemctl restart chargewarden"
    ),
}

# Laptops on which somebody confirmed that the limit works with the kernel files,
# as (sys_vendor, product_name) from /sys/class/dmi/id.
TESTED_MODELS: frozenset[tuple[str, str]] = frozenset()


def find_backend(
    hp: HpAcpiBackend | None = None, sysfs: SysfsBackend | None = None
) -> HpAcpiBackend | SysfsBackend | str:
    """Return the backend for this laptop, or the reason why there is none."""
    hp = hp or HpAcpiBackend()
    if hp.board_is_allowed():
        return hp if hp.is_supported() else NO_DRIVER
    sysfs = sysfs or SysfsBackend()
    return sysfs if sysfs.is_supported() else UNSUPPORTED


def is_tested(dmi: Path = Path("/sys/class/dmi/id")) -> bool:
    try:
        model = tuple(
            (dmi / name).read_text().strip() for name in ("sys_vendor", "product_name")
        )
    except (OSError, UnicodeDecodeError):
        return False
    return model in TESTED_MODELS


def wait_for_drivers(
    queue: Path = Path("/run/udev/queue"), timeout: float = 10.0
) -> None:
    """At boot, wait until udev has loaded the drivers that add the files."""
    deadline = time.monotonic() + timeout
    while queue.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
