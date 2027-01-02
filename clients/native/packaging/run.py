"""Start the installed app from its own folder, whatever the current directory is."""

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "vendor")]
if (certificates := HERE / "certificates.pem").is_file():
    # Python can't read the macOS keychain. This is Mozilla's list, from certifi.
    os.environ.setdefault("SSL_CERT_FILE", str(certificates))

from clients.native.desktop.__main__ import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
