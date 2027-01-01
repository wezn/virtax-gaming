"""Collect the files that the desktop app needs, and nothing else."""

import os
import shutil
import tomllib
import zipfile
from pathlib import Path

from packaging.markers import Marker
from packaging.requirements import Requirement
from packaging.tags import sys_tags
from packaging.utils import canonicalize_name

from tools import wheels

ROOT = Path(__file__).parents[3]
# The version of the app, not of the server. Raise it for every package given to a player.
# Tests build an older one to upgrade from.
VERSION = os.environ.get("VIRTAX_DESKTOP_VERSION", "0.1.0")
SOURCES = (
    *(
        f"clients/native/{name}.py"
        for name in ("__init__", "access", "controls", "formats", "login", "media", "playback", "protocol")
    ),
    *(
        f"clients/native/desktop/{name}.py"
        for name in ("__init__", "__main__", "app", "pairing", "store", "ui")
    ),
    "clients/native/desktop/assets/range.webp",
    *(f"clients/native/probes/{name}.bin" for name in ("av1-10", "av1", "h264-52")),
    "examples/launcher/slipstream.png",
    "web/fonts/manrope-latin-wght-normal.woff2",
    "web/fonts/manrope-LICENSE.txt",
    "web/fonts/space-grotesk-latin-wght-normal.woff2",
    "web/fonts/space-grotesk-LICENSE.txt",
    "LICENSE",
    "NOTICE",
)
DIRECT = ("aiohttp", "pillow")


def requirements(lock):
    """The locked versions of the app's two dependencies and everything they need here."""
    packages = {canonicalize_name(p["name"]): p for p in lock["package"]}
    found, waiting = {}, list(DIRECT)
    while waiting:
        name = waiting.pop()
        if name in found:
            continue
        found[name] = Requirement(f"{name}=={packages[name]['version']}")
        for dependency in packages[name].get("dependencies", ()):
            if "marker" not in dependency or Marker(dependency["marker"]).evaluate():
                waiting.append(canonicalize_name(dependency["name"]))
    return [found[name] for name in sorted(found)]


def vendor(destination, cache):
    """Unpack the hash-checked wheels from uv.lock. Return their names and versions."""
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    chosen = wheels.select(lock, requirements(lock), sys_tags())
    for _, (_, filename, wheel) in sorted(chosen.items()):
        wheels.fetch(cache, filename, wheel, True)
        with zipfile.ZipFile(cache / filename) as archive:
            for name in archive.namelist():
                if ".." in Path(name).parts or Path(name).is_absolute():
                    raise ValueError(f"Unsafe path in {filename}")
            archive.extractall(destination)
    return {name: version for name, (version, _, _) in sorted(chosen.items())}


def collect(destination):
    """Copy the sources with the same layout as the checkout."""
    for name in SOURCES:
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
