#!/bin/sh
# Install, use, upgrade and remove a package on a clean Ubuntu 24.04. Needs Docker and uv sync.
# Usage: clients/native/packaging/verify-deb.sh OLD.deb NEW.deb [screenshot folder]
set -eu
root=$(cd "$(dirname "$0")/../../.." && pwd)
old=$(realpath "$1") new=$(realpath "$2") shots=${3:-$root/.build/desktop-shots}
mkdir -p "$shots"
shots=$(cd "$shots" && pwd)
"$root/.venv/bin/python" -c '
import asyncio, pickle, sys
from clients.native.fixtures import video
from clients.native.protocol import Mode
frames = asyncio.run(video(Mode("av1", 1080, 60, "balanced"), 2, card=True))
open(sys.argv[1], "wb").write(pickle.dumps([f[5:] for f in frames]))' "$root/.build/desktop-frames"
# The fixture library uses the checkout's environment. The app uses only the package.
docker run --rm --init --name "${VIRTAX_VERIFY_NAME:-virtax-verify-$$}" -v "$root:$root:ro" -v "$old:/packages/old.deb:ro" -v "$new:/packages/new.deb:ro" \
  -v "$shots:/shots" -w "$root" -e PYTHONDONTWRITEBYTECODE=1 ubuntu:24.04 sh -euc '
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    # Tools for this test only. None of them is a dependency of the app.
    apt-get install -qq -y --no-install-recommends xvfb xdotool openbox wmctrl imagemagick dbus gnome-keyring libsecret-1-0 \
      ca-certificates openssl desktop-file-utils appstream python3 packagekit packagekit-tools polkitd >/dev/null 2>&1
    mkdir -p /run/dbus
    dbus-daemon --system --fork
    /usr/lib/polkit-1/polkitd --no-debug >/dev/null 2>&1 &
    useradd -m player
    install -d -o player -m 700 /run/player
    printf "#!/bin/sh\nprintf %%s \"\$1\" >/tmp/opened\n" >/usr/local/bin/note-url
    chmod +x /usr/local/bin/note-url
    desktop-file-validate clients/native/packaging/linux/*.desktop
    exec "$0/.venv/bin/python" -m clients.native.packaging.verify_deb \
      --old /packages/old.deb --new /packages/new.deb --frames "$0/.build/desktop-frames" --shots /shots
  ' "$root"
