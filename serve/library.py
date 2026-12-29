"""Explicit, private retention on the worker host. No route streams an archive to a browser."""

import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .admission import Refused
from .bundle import Bundle
from .game import Frame, Point
from .storage import LOCAL, atomic_json, directory, gib_setting, locked_dir, regular, sync_dir

LIBRARY = LOCAL / "library"
FORMAT = "moment.saved/v2"
LEGACY = "moment.saved/v1"
KEY = r"[a-f0-9]{10}"
NAMES = {"run.json", "run.vxpt", "start.vxpt"}
STATES = ("open", "investigating", "fixed", "closed")
log = logging.getLogger(__name__)


class StorageFull(RuntimeError):
    pass


def folder(key):
    if not isinstance(key, str) or not re.fullmatch(KEY, key):
        raise ValueError("Use a local run ID from ./ptm saved")
    if LIBRARY.exists():
        directory(LIBRARY)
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


def point_from(item, name):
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


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def fingerprint(manifest):
    payload = {k: v for k, v in manifest.items() if k != "metadata_sha256"}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def usage():
    directory(LIBRARY)
    budget = gib_setting("PTM_LIBRARY_GIB", 64)
    reserve = gib_setting("PTM_RESERVE_GIB", 4)
    free = shutil.disk_usage(LIBRARY).free
    used = 0
    for path in LIBRARY.iterdir():
        if path.is_symlink() or not path.is_dir():
            continue
        for name in ("start.vxpt", "run.vxpt"):
            with contextlib.suppress(FileNotFoundError):
                used += (path / name).lstat().st_size
    return {
        "used": used,
        "limit": budget,
        "free": free,
        "reserve": reserve,
        "available": max(0, min(budget - used, free - reserve)),
    }


async def keep(engine, room, report):
    directory(LIBRARY)
    # Serialize writers across studios to make the storage ceiling meaningful.
    with locked_dir(LIBRARY):
        dest = folder(report.id)
        if dest.exists():
            raise ValueError("A run with that ID is already saved")
        disk = await asyncio.to_thread(usage)
        if disk["available"] < max(1, room.point.allocated + report.point.allocated):
            raise StorageFull("Not enough library space. Free a saved pair or increase the storage budget.")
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
            "status": "open",
            "label": "",
            "archives": {},
        }
        tmp = Path(tempfile.mkdtemp(prefix=".writing-", dir=LIBRARY))
        try:
            with locked_dir(tmp):
                size = 0
                for name, point in (("start", room.point), ("run", report.point)):
                    path = tmp / (name + ".vxpt")
                    checksum = await engine.write_archive(
                        point, path, maximum=disk["available"] - size, reserve=disk["reserve"]
                    )
                    length = path.stat().st_size
                    size += length
                    if not length or size > disk["available"]:
                        raise StorageFull("The archive exceeds the library storage budget.")
                    manifest["archives"][name] = {"size": length, "sha256": checksum}
                manifest["bytes"] = size
                manifest["metadata_sha256"] = fingerprint(manifest)

                def publish():
                    atomic_json(tmp / "run.json", manifest)
                    tmp.rename(dest)
                    sync_dir(LIBRARY)

                await asyncio.to_thread(publish)
        finally:
            await asyncio.to_thread(shutil.rmtree, tmp, ignore_errors=True)
    log.info("Saved run %s (%d bytes). Reopen with ./ptm review %s", report.id, size, report.id)
    return size


def validate(meta, key):
    if not isinstance(meta, dict) or meta.get("format") not in (FORMAT, LEGACY) or meta.get("id") != key:
        raise ValueError("Incompatible save")
    if meta["format"] == FORMAT and meta.get("metadata_sha256") != fingerprint(meta):
        raise ValueError("Saved metadata checksum mismatch")
    for name in ("saved", "prompt", "author", "note"):
        if not isinstance(meta.get(name), str):
            raise ValueError("Incomplete save")
    if (
        type(meta.get("bytes")) is not int
        or meta["bytes"] <= 0
        or type(meta.get("when")) is not int
        or meta.get("status", "open") not in STATES
        or not isinstance(meta.get("label", ""), str)
    ):
        raise ValueError("Invalid saved run")
    try:
        datetime.fromisoformat(meta["saved"])
        for which in ("start", "run"):
            item = meta[which]
            if not isinstance(item["state"]["outcome"], str) or type(item["state"]["tick"]) is not int:
                raise ValueError("Invalid saved state")
            if not re.fullmatch("[0-9a-f]{64}", item["sha"]) or not item["jpeg"]:
                raise ValueError("Invalid saved screen")
            if meta["format"] == FORMAT:
                info = meta["archives"][which]
                if (
                    type(info["size"]) is not int
                    or info["size"] <= 0
                    or not re.fullmatch("[0-9a-f]{64}", info["sha256"])
                ):
                    raise ValueError("Invalid archive checksum")
        game = meta["game"]
        if game is not None and (
            not isinstance(game["title"], str)
            or not isinstance(game["challenge"], str)
            or not isinstance(game["controls"], list)
            or not all(isinstance(key, str) for key in game["controls"])
        ):
            raise ValueError("Invalid saved game")
    except (KeyError, TypeError, IndexError) as exc:
        raise ValueError("Incomplete save") from exc


@dataclass(frozen=True)
class Archive:
    path: Path
    meta: dict

    @classmethod
    def read(cls, key):
        return cls.read_directory(folder(key), key)

    @classmethod
    def read_directory(cls, path, key):
        """Check one exact pair in the library or a private backup staging area."""
        if (
            not isinstance(key, str)
            or not re.fullmatch(KEY, key)
            or not path.is_dir()
            or path.is_symlink()
            or path.stat().st_uid != os.getuid()
            or path.stat().st_mode & 0o077
        ):
            raise ValueError("Expected a private saved directory. Check ./ptm saved")
        try:
            if any(not regular(path / part) for part in NAMES) or (path / "run.json").stat().st_size > (
                2 << 20
            ):
                raise ValueError("Invalid local save contents")
            meta = json.loads((path / "run.json").read_bytes())
            validate(meta, key)
        except (FileNotFoundError, RecursionError, UnicodeError) as exc:
            raise ValueError("Unreadable saved files") from exc
        return cls(path, meta)

    def summary(self):
        meta = self.meta
        return {
            "id": meta["id"],
            "saved": meta["saved"],
            "bytes": meta["bytes"],
            "author": meta["author"],
            "game": (meta["game"] or {}).get("title", "Neon Quay"),
            "note": meta["note"],
            "label": meta.get("label", ""),
            "status": meta.get("status", "open"),
            "outcome": meta["run"]["state"]["outcome"],
            "checksums": meta["format"] == FORMAT,
        }

    def verify(self):
        if self.meta["format"] == LEGACY:
            if (
                sum((self.path / part).stat().st_size for part in ("start.vxpt", "run.vxpt"))
                != self.meta["bytes"]
            ):
                raise ValueError("Saved archive length mismatch")
            return False
        for which in ("start", "run"):
            path = self.path / (which + ".vxpt")
            info = self.meta["archives"][which]
            if path.stat().st_size != info["size"] or digest(path) != info["sha256"]:
                raise ValueError(f"Saved {which} archive checksum mismatch")
        return True

    def bundle(self):
        game = self.meta["game"]
        if game:
            return Bundle(
                self.path, game["title"], game["challenge"], tuple(game["controls"]), (), game.get("replay")
            )
        return None

    async def point(self, engine, which):
        if which not in ("start", "run"):
            raise ValueError("Unknown saved point")
        name = await engine.load_archive(self.path / (which + ".vxpt"))
        return point_from(self.meta[which], name)


@contextlib.contextmanager
def open_saved(key, *, shared=True):
    path = folder(key)
    if not path.is_dir() or path.is_symlink():
        raise ValueError("Saved run not found")
    with locked_dir(path, shared=shared):
        yield Archive.read(key)


def catalogue(options=None):
    stats = usage()
    runs = []
    damaged = []
    for path in LIBRARY.iterdir():
        if re.fullmatch(KEY, path.name):
            try:
                saved = Archive.read(path.name)
                run = saved.summary()
                if options:
                    run["sources"] = options(saved)
                runs.append(run)
            except (ValueError, OSError, TypeError, KeyError):
                damaged.append(path.name)
    runs.sort(key=lambda item: item["saved"], reverse=True)
    return {"storage": stats, "runs": runs, "unreadable": sorted(damaged)}


def listing():
    items = catalogue()
    for m in items["runs"]:
        print(
            f"{m['id']}  {m['saved'][:16]} UTC  {m['game']}  {m['bytes'] / 2**30:.2f} GiB  {m['status']}  {m['label']}"
        )
    for key in items["unreadable"]:
        print(f"{key}  Unreadable. Check the private library directory.")


def classify(key, status, label):
    if (
        status not in STATES
        or not isinstance(label, str)
        or len(label) > 64
        or (label and not label.isprintable())
    ):
        raise ValueError("Choose a status and use up to 64 printable characters")
    with open_saved(key, shared=False) as saved:
        meta = saved.meta | {"status": status, "label": label.strip()}
        if meta["format"] == FORMAT:
            meta["metadata_sha256"] = fingerprint(meta)
        atomic_json(saved.path / "run.json", meta)


def manage(op, request):
    key = request.get("id")
    try:
        if op == "verify-save":
            with open_saved(key) as saved:
                if not saved.verify():
                    raise Refused("This older save has no checksums. Reopen it to check its screens.")
        elif op == "classify":
            classify(key, request.get("status"), request.get("label"))
        elif op == "forget-save":
            if request.get("confirm") != key or not key:
                raise Refused("Confirm the run to delete.", 400)
            forget(key)
        else:
            raise Refused("Unknown library action.", 400)
    except ValueError as exc:
        raise Refused("Check the saved ID, the label or the integrity of this run.", 400) from exc


def forget(key):
    with open_saved(key, shared=False) as saved:
        if {file.name for file in saved.path.iterdir()} != NAMES:
            raise ValueError("Found additional files. Leaving this directory untouched.")
        # A crash after confirmation can leave an invisible tombstone, never
        # a browsable run with one of the two archives missing.
        deleting = saved.path.with_name(".deleting-" + key)
        saved.path.rename(deleting)
        sync_dir(LIBRARY)
        for name in NAMES:
            (deleting / name).unlink()
        deleting.rmdir()
        sync_dir(LIBRARY)


def reap_incomplete():
    """Only remove abandoned staging directories with recognized content."""
    if LIBRARY.exists():
        directory(LIBRARY)
    for tmp in LIBRARY.glob(".*"):
        if not re.fullmatch(r"\.(writing-[a-z0-9_]{8}|deleting-[a-f0-9]{10})", tmp.name):
            continue
        if tmp.is_symlink() or not tmp.is_dir() or tmp.stat().st_uid != os.getuid():
            continue
        with contextlib.suppress(RuntimeError, FileNotFoundError), locked_dir(tmp):
            items = list(tmp.iterdir())
            if items and all(
                (f.name in NAMES or re.fullmatch(r"\.tmp-[a-z0-9_]{8}", f.name)) and regular(f)
                for f in items
            ):
                for f in items:
                    f.unlink()
                tmp.rmdir()
