#!/bin/sh
# Install ChargeWarden for the whole system. Run it again to update.
# Usage: sudo packaging/install.sh
set -eu

PYTHON=/usr/bin/python3
LIB_DIR=/usr/local/lib/chargewarden
BIN_FILE=/usr/local/bin/chargewarden
UNIT_DIR=/etc/systemd/system
PACKAGE_DIR=/usr/lib/chargewarden

fail() {
    echo "install: $*" >&2
    exit 1
}

cd "$(dirname "$0")/.."

# 1. Check everything before changing anything.
[ "$(id -u)" -eq 0 ] || fail "please run this with sudo"
[ ! -e "$PACKAGE_DIR" ] ||
    fail "the .deb package is installed. Remove it first: sudo apt remove chargewarden"
"$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 11))' ||
    fail "Python 3.11 or newer is needed"
modprobe acpi_call ||
    fail "acpi_call can't be loaded. Try: sudo apt install acpi-call-dkms"
PYTHONPATH=src "$PYTHON" -B -c '
import sys
from chargewarden.backends.hp_acpi import HpAcpiBackend
sys.exit(not HpAcpiBackend().is_supported())' ||
    fail "this laptop is not supported"

# 2. Stop an installed version. This allows charging until the new one starts.
if [ -e "$UNIT_DIR/chargewarden.service" ]; then
    systemctl stop chargewarden.service
fi
if pgrep -f 'chargewarden\.daemon' >/dev/null; then
    fail "the service is running in a terminal. Stop it with Ctrl+C first"
fi

# 3. Copy the program, the command and the systemd units.
rm -rf "$LIB_DIR"
install -d -m 755 "$LIB_DIR/chargewarden/backends"
install -m 644 src/chargewarden/*.py "$LIB_DIR/chargewarden/"
install -m 644 src/chargewarden/backends/*.py "$LIB_DIR/chargewarden/backends/"
install -m 755 packaging/chargewarden "$BIN_FILE"
install -m 644 packaging/chargewarden.service packaging/chargewarden-resume.service \
    "$UNIT_DIR/"

# 4. Start now and at every boot.
systemctl daemon-reload
systemctl enable chargewarden.service chargewarden-resume.service
systemctl start chargewarden.service ||
    fail "the service did not start. See: journalctl -u chargewarden"

echo "ChargeWarden is installed and running. Try: chargewarden status"
