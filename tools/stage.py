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
PIN = "2bc04c1145fc9ce7146a85f3152a1876c90c3cce"
WINDOW_COMMON = ("xvfb", "libxtst6", "libgl1", "fonts-dejavu-core")
WEB_RUNTIME = ("python3-gi", "gir1.2-webkit2-4.1")
WEB_RUNTIMES = {"web": WEB_RUNTIME, "godot4-web": WEB_RUNTIME}
NATIVE_RUNTIME = (
    "libsdl2-2.0-0",
    "libglfw3",
    "libsdl2-image-2.0-0",
    "libsdl2-ttf-2.0-0",
    "libsdl2-mixer-2.0-0",
)
WINDOW_RUNTIMES = {
    "native": NATIVE_RUNTIME,
    # Linux exports include their own Godot engine and use the existing X11 libraries.
    "godot4": NATIVE_RUNTIME,
    "pygame": ("python3-pygame",),
    "love": ("love",),
    "godot3": ("godot3-runner",),
    **WEB_RUNTIMES,
}
WINDOW_REQUESTS = sorted(
    {
        *WINDOW_COMMON,
        *(p for name, packages in WINDOW_RUNTIMES.items() if name not in WEB_RUNTIMES for p in packages),
    }
)
# Keep the browser dependencies out of native and Python game uploads. Each
# layer is a complete addition to the same small Mesa base.
LAYERS = {"windows": WINDOW_REQUESTS, "web": sorted({*WINDOW_COMMON, *WEB_RUNTIME})}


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


def verify_windows(path=STAGE, *, layer="windows"):
    """The optional debs must match the signed package index in this exact base stage."""
    requested = LAYERS[layer]
    try:
        config = json.loads((path / f"{layer}.json").read_text())
        base = json.loads((path / "manifest.json").read_text())
        tar = path / f"{layer}.tar"
        if config["base_sha256"] == base["guest_sha256"] and config["requested"] == requested:
            with tar.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() == config["sha256"]:
                    return tar
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        pass
    raise RuntimeError(f"Missing or outdated {layer} packages. Run ./ptm setup --{layer} on the worker.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--windows", action="store_true", help="Include the optional Linux game runtimes")
    parser.add_argument("--web", action="store_true", help="Include the optional offline HTML5 runtime")
    opts = parser.parse_args()
    if not opts.verify:
        script = CHECKOUT / "worker/gpu/tests/mesa_stage.py"
        if not script.is_file():
            raise SystemExit(f"Set VIRTAX_SRC to your wezn/virtax-arm64 checkout ({PIN})")
        subprocess.run([sys.executable, "-B", script, "--output", STAGE], check=True)
    print(verify_stage())
    for layer in LAYERS:
        if not getattr(opts, layer):
            continue
        if not opts.verify:
            from tools.window_stage import prepare

            prepare(STAGE, layer=layer)
        print(verify_windows(layer=layer))


if __name__ == "__main__":
    main()
