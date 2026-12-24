#!/bin/sh
# Build dist/chargewarden_VERSION_all.deb. Needs no root.
# Usage: packaging/build-deb.sh [OUTPUT_DIR]
set -eu
umask 022

OUT_DIR=$(realpath -m "${1:-$(dirname "$0")/../dist}")
cd "$(dirname "$0")/.."

VERSION=$(PYTHONPATH=src python3 -B -c 'import chargewarden as c; print(c.__version__)')
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
ROOT="$TMP/root"
LIB="$ROOT/usr/lib/chargewarden/chargewarden"
UNITS="$ROOT/usr/lib/systemd/system"
DOC="$ROOT/usr/share/doc/chargewarden"
EXTENSION="$ROOT/usr/share/gnome-shell/extensions/chargewarden@eldarrr21.github.io"

install -d "$ROOT/DEBIAN" "$ROOT/usr/bin" "$LIB/backends" "$UNITS" "$DOC" \
    "$EXTENSION/icons"
install -m 644 src/chargewarden/*.py "$LIB/"
install -m 644 src/chargewarden/backends/*.py "$LIB/backends/"
install -m 644 extension/*.js extension/metadata.json extension/stylesheet.css \
    "$EXTENSION/"
install -m 644 extension/icons/*.svg "$EXTENSION/icons/"
install -m 644 README.md "$DOC/"
install -m 644 LICENSE "$DOC/copyright"
install -m 644 packaging/chargewarden-resume.service "$UNITS/"
# install.sh uses /usr/local, a package has to use /usr.
for pair in "chargewarden $ROOT/usr/bin" "chargewarden.service $UNITS"; do
    sed 's|/usr/local/lib/|/usr/lib/|g' "packaging/${pair%% *}" \
        >"${pair#* }/${pair%% *}"
done
chmod 755 "$ROOT/usr/bin/chargewarden"

install -m 755 packaging/deb/preinst packaging/deb/postinst packaging/deb/prerm \
    packaging/deb/postrm "$ROOT/DEBIAN/"
SIZE=$(du -k -s --apparent-size "$ROOT/usr" | cut -f1)
sed -e "s/@VERSION@/$VERSION/" -e "s/@SIZE@/$SIZE/" packaging/deb/control \
    >"$ROOT/DEBIAN/control"

mkdir -p "$OUT_DIR"
# xz: also readable by older versions of dpkg.
dpkg-deb --root-owner-group -Zxz --build "$ROOT" \
    "$OUT_DIR/chargewarden_${VERSION}_all.deb"
