#!/bin/sh
# Remove ChargeWarden and allow charging again.
# Usage: sudo packaging/uninstall.sh [--force]
# --force removes the files even if charging could not be allowed.
set -eu

PYTHON=/usr/bin/python3
LIB_DIR=/usr/local/lib/chargewarden
BIN_FILE=/usr/local/bin/chargewarden
UNIT_DIR=/etc/systemd/system
RUN_DIR=/run/chargewarden
CONFIG_DIR=/etc/chargewarden
STATE_DIR=/var/lib/chargewarden
PACKAGE_DIR=/usr/lib/chargewarden

fail() {
    echo "uninstall: $*" >&2
    exit 1
}

[ "$(id -u)" -eq 0 ] || fail "please run this with sudo"
[ ! -e "$PACKAGE_DIR" ] ||
    fail "the .deb package is installed. Remove it with: sudo apt remove chargewarden"
case "${1:-}" in
    "" | --force) ;;
    *) fail "unknown option: $1" ;;
esac

# 1. Stop the service. This already ends the limit.
for unit in chargewarden-resume.service chargewarden.service; do
    if [ -e "$UNIT_DIR/$unit" ]; then
        systemctl disable --now "$unit"
    fi
done

# 2. End the limit once more and check that it worked, while the program that
#    can do it still exists.
if [ -d "$LIB_DIR" ]; then
    modprobe acpi_call 2>/dev/null || true
    if ! PYTHONPATH="$LIB_DIR" "$PYTHON" -B -m chargewarden.daemon --release; then
        [ "${1:-}" = --force ] ||
            fail "could not allow charging, so nothing was removed. Try again," \
                "or use --force to remove the files anyway"
        echo "uninstall: charging may still be stopped" >&2
    fi
fi

# 3. Remove the files.
rm -f "$UNIT_DIR/chargewarden.service" "$UNIT_DIR/chargewarden-resume.service"
rm -f "$BIN_FILE"
rm -rf "$LIB_DIR" "$RUN_DIR"
rmdir "$STATE_DIR" 2>/dev/null || true
systemctl daemon-reload

echo "ChargeWarden is removed."
echo "If you install the .deb package next, run \"hash -r\" or open a new terminal."
echo "Otherwise this terminal may still look for $BIN_FILE."
if [ -d "$CONFIG_DIR" ]; then
    echo "Your settings are still in $CONFIG_DIR. Delete them with:"
    echo "  sudo rm -r $CONFIG_DIR"
fi
