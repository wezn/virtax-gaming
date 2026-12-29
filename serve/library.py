"""Explicit, private retention on the worker host. No route streams an archive to a browser."""

import asyncio
import base64
import contextlib
import fcntl
import json
import logging
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .bundle import Bundle
from .game import ROOT, Frame, Point

LIBRARY = ROOT / ".local/library"
FORMAT = "moment.saved/v1"
KEY = r"[a-f0-9]{10}"
log = logging.getLogger(__name__)


def folder(key):
    if not isinstance(key, str) or not re.fullmatch(KEY, key):
        raise ValueError("Use a local run ID from ./ptm saved")
    return LIBRARY / key


def describe(point):
    return {
        "state": point.state,
        "sha": point.first.sha,
        "jpeg": base64.b64encode(point.first.jpeg).decode("ascii"),
        "commands": point.commands,
        "capture_ms": point.capture_ms,
        "build": point.build,
        "gpu_bytes": point.gpu_bytes,
        "allocated": point.allocated,
    }


async def keep(engine, room, report):
    dest = folder(report.id)
    LIBRARY.mkdir(parents=True, mode=0o700, exist_ok=True)
    if dest.exists():
        raise ValueError("A run with that ID is already saved")
    have = shutil.disk_usage(LIBRARY).free
    if have < room.point.allocated + report.point.allocated + 2**30:
        raise RuntimeError("Insufficient free space to retain the VM archives")
    manifest = {
        "format": FORMAT,
        "id": report.id,
        "saved": datetime.now(UTC).isoformat(),
        "game": engine.bundle.public() if engine.bundle else None,
        "prompt": room.prompt,
        "author": report.author,
        "note": report.note,
        "when": report.when,
        "start": describe(room.point),
        "run": describe(report.point),
    }
    # Do not expose incomplete saves to list/review. The engine lease owns the inputs
    # until both archives and their metadata have been flushed.
    tmp = Path(tempfile.mkdtemp(prefix=".writing-", dir=LIBRARY))
    lock = os.open(tmp, os.O_DIRECTORY | os.O_RDONLY)
    fcntl.flock(lock, fcntl.LOCK_EX)

    def publish():
        manifest["bytes"] = sum(file.stat().st_size for file in tmp.iterdir())
        with (tmp / "run.json").open("x") as f:
            json.dump(manifest, f)
            f.flush()
            os.fsync(f.fileno())
        tmp.rename(dest)

    try:
        await engine.write_archive(room.point, tmp / "start.vxpt")
        await engine.write_archive(report.point, tmp / "run.vxpt")
        await asyncio.to_thread(publish)
    finally:
        os.close(lock)
        await asyncio.to_thread(shutil.rmtree, tmp, ignore_errors=True)
    log.info(
        "Saved run %s (%d bytes). Reopen with ./ptm review %s", report.id, manifest["bytes"], report.id
    )
    return manifest["bytes"]


@dataclass(frozen=True)
class Archive:
    path: Path
    meta: dict

    @classmethod
    def read(cls, key):
        path = folder(key)
        if (
            not path.is_dir()
            or path.is_symlink()
            or path.stat().st_uid != os.getuid()
            or path.stat().st_mode & 0o077
        ):
            raise ValueError("Expected a private saved directory. Check ./ptm saved")
        for part in ("run.json", "start.vxpt", "run.vxpt"):
            file = path / part
            if file.is_symlink() or not file.is_file() or file.stat().st_uid != os.getuid():
                raise ValueError("Invalid local save contents")
        meta = json.loads((path / "run.json").read_bytes())
        if meta.get("format") != FORMAT or meta.get("id") != key:
            raise ValueError("Incompatible save")
        return cls(path, meta)

    def bundle(self):
        game = self.meta["game"]
        if game:
            # Executable and assets are already in the two captured disks.
            return Bundle(self.path, game["title"], game["challenge"], tuple(game["controls"]), ())
        return None

    async def point(self, engine, which):
        item = self.meta[which]
        name = await engine.load_archive(self.path / (which + ".vxpt"))
        frame = Frame(item["sha"], base64.b64decode(item["jpeg"], validate=True))
        return Point(
            name,
            item["state"],
            frame,
            tuple(map(tuple, item["commands"])),
            item["capture_ms"],
            item["build"],
            item["gpu_bytes"],
            item["allocated"],
        )


def listing():
    for path in sorted(LIBRARY.glob("*")):
        if re.fullmatch(KEY, path.name):
            m = Archive.read(path.name).meta
            game = (m["game"] or {}).get("title", "Neon Quay")
            print(f"{m['id']}  {m['saved'][:16]} UTC  {game}  {m['bytes'] / 2**30:.2f} GiB")


def forget(key):
    saved = Archive.read(key)
    names = {"run.json", "run.vxpt", "start.vxpt"}
    if {file.name for file in saved.path.iterdir()} != names:
        raise ValueError("Found additional files. Leaving this directory untouched.")
    for name in names:
        (saved.path / name).unlink()
    saved.path.rmdir()


def reap_incomplete():
    """Only remove abandoned staging directories with recognized content."""
    for tmp in LIBRARY.glob(".writing-*"):
        if not re.fullmatch(r"\.writing-[a-z0-9_]{8}", tmp.name) or tmp.is_symlink() or not tmp.is_dir():
            continue
        fd = os.open(tmp, os.O_DIRECTORY | os.O_RDONLY)
        try:
            with contextlib.suppress(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                items = list(tmp.iterdir())
                if items and all(
                    f.name in ("start.vxpt", "run.vxpt", "run.json") and f.is_file() for f in items
                ):
                    for f in items:
                        f.unlink()
                    tmp.rmdir()
        finally:
            os.close(fd)
