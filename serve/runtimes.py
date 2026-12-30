"""Private, opt-in Virtax snapshots of installed game runtimes, before game upload."""

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass

from tools.stage import WINDOW_RUNTIMES

from .sizing import POINT_GIB
from .storage import GIB, LOCAL, InUse, directory, gib_setting, locked_dir, private, regular, sync_dir

log = logging.getLogger(__name__)
ROOT = LOCAL / "runtimes"
LIMIT = POINT_GIB * GIB
HEX = r"[a-f0-9]{64}"
# An atomic rename commits the recipe, resolved image and checksum together.
NAME = re.compile(rf"({HEX})-({HEX})-({HEX})\.vxpt")
WORKER_FILES = (
    "bin/virtax-worker",
    "bin/virtax-vmm",
    "bin/virtax-gpud",
    "bin/virtax-virgl",
    "bin/libvirglrenderer.so.1",
    "bin/gateway.py",
    "bin/keeper.py",
    "guest/Image",
    "guest/initramfs.cpio",
)


class ArchiveRejected(RuntimeError):
    """The worker declined an archive import."""


def profile(name):
    if name not in WINDOW_RUNTIMES:
        raise ValueError("Unknown game runtime")
    # Both use the same X11/SDL libraries. The engine ships in the game folder.
    return "native" if name == "godot4" else name


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fingerprint(home, node, stage, layer, spec):
    recipe = {
        "format": "moment.runtime/v1",
        "worker": str(home),
        "arch": node["arch"],
        "kernel": node["kernel"],
        "files": {name: checksum(home / name) for name in WORKER_FILES},
        "mesa": checksum(stage),
        "layer": checksum(layer),
        "spec": spec,
    }
    return hashlib.sha256(json.dumps(recipe, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class Snapshot:
    recipe: str
    image: str
    sha256: str

    def filename(self):
        name = f"{self.recipe}-{self.image}-{self.sha256}.vxpt"
        if not NAME.fullmatch(name):
            raise ValueError("Invalid runtime identity")
        return name


def files(folder):
    for path in folder.iterdir():
        match = NAME.fullmatch(path.name)
        if match:
            if not regular(path) or path.stat().st_mode & 0o077:
                raise ValueError("Expected a private runtime archive")
            yield path, Snapshot(*match.groups())


@contextlib.contextmanager
def access(name, *, write=False, create=False):
    folder = ROOT / profile(name)
    if create:
        directory(ROOT)
        directory(folder)
    else:
        private(ROOT)
        private(folder)
    with locked_dir(folder, shared=not write):
        yield folder


async def load(engine, name, identity):
    """Check the whole archive before letting the worker import it."""
    try:
        with access(name) as folder:
            items = list(files(folder))
            if not items:
                return None
            recipe = await asyncio.to_thread(identity)
            for path, record in items:
                if record.recipe != recipe:
                    continue
                if (
                    not 0 < path.stat().st_size <= LIMIT
                    or await asyncio.to_thread(checksum, path) != record.sha256
                ):
                    raise ValueError("Runtime archive checksum mismatch")
                return await engine.load_archive(path)
            log.info("Prepared %s runtime is out of date. Installing from the verified packages.", name)
    except FileNotFoundError:
        pass
    except (ValueError, InUse, ArchiveRejected) as exc:
        log.warning("Skipping prepared %s runtime. %s", name, exc)
    return None


def clear(folder, keep=None):
    removed = False
    pending = folder / "pending"
    if pending.exists() and regular(pending):
        pending.unlink()
        removed = True
    for path, _ in files(folder):
        if path != keep:
            path.unlink()
            removed = True
    sync_dir(folder)
    return removed


async def save(engine, name, point, recipe, image):
    with access(name, write=True, create=True) as folder:
        pending = folder / "pending"
        if pending.exists() and regular(pending):
            pending.unlink()
        try:
            sha = await engine.write_archive(
                point, pending, maximum=LIMIT, reserve=gib_setting("PTM_RESERVE_GIB", 4)
            )
            target = folder / Snapshot(recipe, image.removeprefix("sha256:"), sha).filename()
            pending.chmod(0o600)
            os.replace(pending, target)
            sync_dir(folder)
            clear(folder, keep=target)
            return target.stat().st_size
        finally:
            if pending.exists() and regular(pending):
                pending.unlink()


def listing():
    items = []
    for name in sorted({profile(p) for p in WINDOW_RUNTIMES}):
        with contextlib.suppress(FileNotFoundError), access(name) as folder:
            for path, record in files(folder):
                items.append(
                    {"runtime": name, "bytes": path.stat().st_size, "image": f"sha256:{record.image}"}
                )
    return items


def remove(name):
    with contextlib.suppress(FileNotFoundError), access(name, write=True) as folder:
        return clear(folder)
    return False
