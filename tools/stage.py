"""Use the pinned GPU fork's signed, offline Mesa guest archive. Never install host packages."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECKOUT = Path(os.getenv("VIRTAX_SRC", ROOT.parent / "virtax-gpu")).resolve()
STAGE = Path(os.getenv("VIRTAX_MESA", CHECKOUT / "worker/gpu/.build/mesa")).resolve()
PIN = "4790010a339853b9d7a2ed148396d0b271344266"


def verify_stage(path=STAGE):
    try:
        spec = json.loads((path / "manifest.json").read_text())
        tar = path / "guest.tar"
        with tar.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != spec["guest_sha256"]:
                raise RuntimeError("The staged guest archive changed. Rebuild the Mesa stage.")
        return tar
    except FileNotFoundError as exc:
        raise RuntimeError(
            f"No staged Mesa archive in {path}. Run ./ptm setup with VIRTAX_SRC set."
        ) from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true")
    opts = parser.parse_args()
    if not opts.verify:
        script = CHECKOUT / "worker/gpu/tests/mesa_stage.py"
        if not script.is_file():
            raise SystemExit(f"Set VIRTAX_SRC to your wezn/virtax-arm64 checkout ({PIN})")
        subprocess.run([sys.executable, "-B", script, "--output", STAGE], check=True)
    print(verify_stage())


if __name__ == "__main__":
    main()
