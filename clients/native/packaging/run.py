"""Start the installed app from its own folder, whatever the current directory is."""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "vendor")]

from clients.native.desktop.__main__ import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
