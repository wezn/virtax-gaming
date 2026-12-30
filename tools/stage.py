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
WINDOW_COMMON = ("xvfb", "libxtst6", "libgl1", "fonts-dejavu-core")
WINDOW_RUNTIMES = {
    "native": (
        "libsdl2-2.0-0",
        "libglfw3",
        "libsdl2-image-2.0-0",
        "libsdl2-ttf-2.0-0",
        "libsdl2-mixer-2.0-0",
    ),
    "pygame": ("python3-pygame",),
    "love": ("love",),
    "godot3": ("godot3-runner",),
}
WINDOW_REQUESTS = sorted({*WINDOW_COMMON, *(p for group in WINDOW_RUNTIMES.values() for p in group)})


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


def verify_windows(path=STAGE):
    """The optional debs must match the signed package index in this exact base stage."""
    try:
        config = json.loads((path / "windows.json").read_text())
        base = json.loads((path / "manifest.json").read_text())
        tar = path / "windows.tar"
        if config["base_sha256"] == base["guest_sha256"] and config["requested"] == WINDOW_REQUESTS:
            with tar.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() == config["sha256"]:
                    return tar
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        pass
    raise RuntimeError("Missing or outdated window packages. Run ./ptm setup --windows on the worker.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--windows", action="store_true", help="Include the optional Linux game runtimes")
    opts = parser.parse_args()
    if not opts.verify:
        script = CHECKOUT / "worker/gpu/tests/mesa_stage.py"
        if not script.is_file():
            raise SystemExit(f"Set VIRTAX_SRC to your wezn/virtax-arm64 checkout ({PIN})")
        subprocess.run([sys.executable, "-B", script, "--output", STAGE], check=True)
    print(verify_stage())
    if opts.windows:
        if not opts.verify:
            from tools.window_stage import prepare

            prepare(STAGE)
        print(verify_windows())


if __name__ == "__main__":
    main()
