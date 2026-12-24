#!/bin/sh
# Run try_in_shell.py with other GNOME versions, in Docker containers without network
# and without access to the hardware.
# Usage: tests/extension/try_in_containers.sh OUTPUT_DIR [UBUNTU_RELEASE...]
set -eu

OUT=$(realpath -m "$1")
shift
cd "$(dirname "$0")/../.."
for release in ${*:-26.04}; do
    image="chargewarden-gnome:$release"
    docker build -q -t "$image" --build-arg "RELEASE=$release" - \
        <tests/extension/Dockerfile >/dev/null
    mkdir -p "$OUT/$release"
    chmod 777 "$OUT/$release"
    docker run --rm --network none "$image" gnome-shell --version
    docker run --rm --init --network none --shm-size 1g \
        -v "$PWD:/project:ro" -v "$OUT/$release:/out" \
        "$image" python3 -Bu /project/tests/extension/try_in_shell.py /out
done
