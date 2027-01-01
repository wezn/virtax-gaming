"""Download one pinned file, and refuse it if its SHA-256 differs.

Usage: python -m clients.native.packaging.fetch NAME FOLDER
"""

import hashlib
import json
import sys
from pathlib import Path
from urllib.request import urlopen

PINS = json.loads((Path(__file__).parent / "downloads.json").read_text())


def fetch(name, folder):
    """Returns FOLDER/NAME.archive. The network is only used the first time."""
    pin = PINS[name]
    path = Path(folder) / f"{name}.archive"
    if path.is_file():
        data = path.read_bytes()
    else:
        with urlopen(pin["url"], timeout=60) as reply:
            data = reply.read(128 << 20)
    if hashlib.sha256(data).hexdigest() != pin["sha256"]:
        raise SystemExit(f"{name} doesn't match its pinned SHA-256")
    path.write_bytes(data)
    return path


if __name__ == "__main__":
    print(fetch(*sys.argv[1:]))
