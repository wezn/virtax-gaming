#!/bin/sh
# Build the Linux package in a clean Ubuntu 24.04 container. Needs Docker.
# Usage: clients/native/packaging/build-deb.sh [output folder]
set -eu
root=$(cd "$(dirname "$0")/../../.." && pwd)
out=${1:-$root/dist}
mkdir -p "$out" "$root/.build/desktop-wheels"
out=$(cd "$out" && pwd)
# Dates in the package come from the last commit, never from the clock.
epoch=${SOURCE_DATE_EPOCH:-$(git -C "$root" log -1 --format=%ct)}
docker build -q -t virtax-gaming-deb-build - <"$root/clients/native/packaging/Dockerfile" >/dev/null
# Give the results to whoever owns the output folder. Rootless Docker maps that to root.
docker run --rm -e SOURCE_DATE_EPOCH="$epoch" -e PYTHONDONTWRITEBYTECODE=1 \
  ${VIRTAX_DESKTOP_VERSION:+-e VIRTAX_DESKTOP_VERSION="$VIRTAX_DESKTOP_VERSION"} \
  -v "$root:/source:ro" -v "$root/.build/desktop-wheels:/wheels" -v "$out:/out" -w /source \
  virtax-gaming-deb-build sh -ec 'python3 -m clients.native.packaging.deb --out /out --cache /wheels
    chown -R --reference=/source/clients/native /wheels
    chown --reference=/source/clients/native /out/*.deb'
