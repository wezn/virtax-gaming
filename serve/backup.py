"""Offline copies of explicitly saved games and reports. Never copy worker leases or links."""

import contextlib
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from . import library, results
from .storage import LOCAL, atomic_bytes, atomic_json, directory, gib_setting, locked_dir, regular, sync_dir

FORMAT = "moment.backup/v1"
MANIFEST = "backup.json"
MAX_MANIFEST = 4 << 20
BLOCK = 1 << 20


def check_root(path):
    if not path.is_absolute() or not LOCAL.is_absolute():
        raise ValueError("Choose absolute backup and state directories")
    resolved = path.resolve()
    if resolved.is_relative_to(LOCAL.resolve()) or LOCAL.resolve().is_relative_to(resolved):
        raise ValueError("Keep backups and studio state in separate directories")
    if path.is_symlink():
        raise ValueError("Choose a backup directory without a symbolic link")


def private(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError(f"Expected a private, owned directory at {path}")


def names(folder, pattern, *, live=False):
    if live and not folder.exists() and not folder.is_symlink():
        return []
    private(folder)
    entries = []
    for child in folder.iterdir():
        if re.fullmatch(pattern, child.name):
            entries.append(child.name)
        elif not live:
            raise ValueError("Unexpected entry in backup")
    return sorted(entries)


def stamp(path, dest=None):
    """Hash while copying. Refuse special files, links and changes in length."""
    if not regular(path):
        raise ValueError("Invalid backup file")
    size = path.stat().st_size
    sha = hashlib.sha256()
    with contextlib.ExitStack() as stack:
        src = stack.enter_context(path.open("rb"))
        if dest:
            fd = os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            target = stack.enter_context(os.fdopen(fd, "wb"))
        pos = 0
        while pos < size:
            if dest and pos % (64 * BLOCK) == 0:
                space(dest.parent, min(size - pos, 64 * BLOCK))
            chunk = src.read(min(BLOCK, size - pos))
            if not chunk:
                raise ValueError("Short file during backup")
            if dest:
                target.write(chunk)
            sha.update(chunk)
            pos += len(chunk)
        if src.read(1):
            raise ValueError("File changed during backup")
        if dest:
            target.flush()
            os.fsync(target.fileno())
    return {"size": size, "sha256": sha.hexdigest()}


def pair(folder, key, dest=None):
    """Use locally enumerated names only. The manifest never supplies filesystem paths."""
    saved = library.Archive.read_directory(folder, key)
    if {part.name for part in folder.iterdir()} != saved.files:
        raise ValueError(f"Unexpected files in saved run {key}")
    files = {name: stamp(folder / name, dest / name if dest else None) for name in sorted(saved.files)}
    archives = {name: files[name + ".vxpt"] for name in library.point_names(saved.meta)}
    if sum(x["size"] for x in archives.values()) != saved.meta["bytes"]:
        raise ValueError(f"Saved archive length mismatch for {key}")
    legacy = saved.meta["format"] == library.LEGACY
    if not legacy and archives != saved.meta["archives"]:
        raise ValueError(f"Saved archive checksum mismatch for {key}")
    if dest:
        sync_dir(dest)
    return files, legacy


def scan(home, *, dest=None):
    """Measure every file, checking the original per-save checksums as well."""
    live = dest is not None
    runs = names(home / "library", library.KEY, live=live)
    sets = names(home / "results", results.KEY + r"\.json", live=live)
    if not runs and not sets:
        raise ValueError("No saved games or results to back up")
    if dest:
        # Avoid starting a multi-GiB copy that cannot fit. Recheck as it streams.
        size = sum((home / "results" / name).lstat().st_size for name in sets)
        for key in runs:
            folder = home / "library" / key
            private(folder)
            saved = library.Archive.read_directory(folder, key)
            size += sum((folder / name).lstat().st_size for name in saved.files)
        space(dest, size)
    measured = {"library": {}, "results": {}, "legacy_runs": 0}
    for key in runs:
        target = directory(dest / "library" / key) if dest else None
        files, legacy = pair(home / "library" / key, key, target)
        measured["library"][key] = files
        measured["legacy_runs"] += int(legacy)
    for name in sets:
        path = home / "results" / name
        results.read_file(path)
        measured["results"][name] = stamp(path, dest / "results" / name if dest else None)
    return measured


def size_of(data):
    return sum(f["size"] for group in data["library"].values() for f in group.values()) + sum(
        f["size"] for f in data["results"].values()
    )


def summary(data):
    return {
        "created": data["created"],
        "runs": len(data["library"]),
        "saved_starts": sum("run.vxpt" not in files for files in data["library"].values()),
        "result_sets": len(data["results"]),
        "bytes": size_of(data),
        "legacy_runs": data["legacy_runs"],
        "metadata_sha256": data["metadata_sha256"],
    }


def space(folder, size):
    if size and shutil.disk_usage(folder).free < size + gib_setting("PTM_RESERVE_GIB", 4):
        raise library.StorageFull("Not enough disk space above PTM_RESERVE_GIB")


@contextlib.contextmanager
def lock_state(*, write=False):
    # Lock all visible pairs too. Relabel and delete hold the individual directory lock.
    with contextlib.ExitStack() as stack:
        for path in (LOCAL, library.LIBRARY, results.FOLDER):
            if write:
                directory(path)
            elif not path.exists() and not path.is_symlink():
                continue
            private(path)
            if path != LOCAL:
                stack.enter_context(locked_dir(path, shared=not write))
        for key in names(library.LIBRARY, library.KEY, live=True):
            stack.enter_context(locked_dir(library.LIBRARY / key, shared=True))
        yield


def create(path):
    check_root(path)
    if path.exists():
        raise ValueError("Choose a new, unused backup directory")
    temp = Path(tempfile.mkdtemp(dir=path.parent, prefix=".ptm-backup-"))
    try:
        directory(temp / "library")
        directory(temp / "results")
        with lock_state():
            measured = scan(LOCAL, dest=temp)
        meta = {"format": FORMAT, "created": datetime.now(UTC).isoformat(), **measured}
        meta["metadata_sha256"] = library.fingerprint(meta)
        for sub in ("results", "library"):
            sync_dir(temp / sub)
        atomic_json(temp / MANIFEST, meta)
        if verified(temp) != meta:
            raise ValueError("Backup changed during verification")
        if path.exists() or path.is_symlink():
            raise ValueError("Choose a new, unused backup directory")
        temp.rename(path)
        sync_dir(path.parent)
        return summary(meta)
    finally:
        if temp.exists():
            shutil.rmtree(temp)


def verified(path):
    check_root(path)
    private(path)
    manifest = path / MANIFEST
    if (
        {p.name for p in path.iterdir()} != {"library", "results", MANIFEST}
        or not regular(manifest)
        or manifest.stat().st_size > MAX_MANIFEST
    ):
        raise ValueError("Invalid backup contents")
    try:
        meta = json.loads(manifest.read_bytes())
        if (
            not isinstance(meta, dict)
            or meta.get("format") != FORMAT
            or meta.get("metadata_sha256") != library.fingerprint(meta)
            or not isinstance(meta.get("created"), str)
            or datetime.fromisoformat(meta["created"]).tzinfo is None
        ):
            raise ValueError("Invalid backup manifest or metadata checksum")
        actual = {"format": FORMAT, "created": meta["created"], **scan(path)}
        if library.fingerprint(actual) != meta["metadata_sha256"]:
            raise ValueError("Backup contents do not match the manifest")
    except RecursionError as exc:
        raise ValueError("Invalid backup manifest") from exc
    return meta


def location(folder):
    while not folder.exists():
        folder = folder.parent
    return folder


def plan_restore(meta):
    """Reject the entire operation up front if any existing ID differs or a quota would fail."""
    missing = {"library": {}, "results": {}}
    for name, files in meta["library"].items():
        path = library.LIBRARY / name
        if not path.exists() and not path.is_symlink():
            missing["library"][name] = files
        elif pair(path, name)[0] != files:
            raise ValueError(f"Existing saved run {name} differs. No files replaced.")
    for name, record in meta["results"].items():
        path = results.FOLDER / name
        if not path.exists() and not path.is_symlink():
            missing["results"][name] = record
        else:
            results.read_file(path)
            if stamp(path) != record:
                raise ValueError(f"Existing saved results {path.stem} differ. No files replaced.")
    if missing["library"]:
        added = sum(
            item["size"]
            for files in missing["library"].values()
            for name, item in files.items()
            if name.endswith(".vxpt")
        )
        limit = gib_setting("PTM_LIBRARY_GIB", 64)
        used = library.usage()["used"] if library.LIBRARY.exists() else 0
        if added + used > limit:
            raise library.StorageFull("Restored runs would exceed PTM_LIBRARY_GIB")
    if missing["results"]:
        count = sum(1 for _ in results.FOLDER.glob("*.json"))
        if count + len(missing["results"]) > results.MAX_SETS:
            raise library.StorageFull("Restored results would exceed the result set limit")
    lib, sets = location(library.LIBRARY), location(results.FOLDER)
    total = size_of(missing)
    if lib.stat().st_dev == sets.stat().st_dev:
        space(lib, total)
    else:
        records = sum(f["size"] for f in missing["results"].values())
        space(lib, total - records)
        space(sets, records)
    return missing


def publish(path, missing):
    # Stage and verify all pairs before publishing even one. Each rename is atomic.
    with contextlib.ExitStack() as stack:
        ready = {}
        for key, expected in missing["library"].items():
            tmp = Path(
                stack.enter_context(tempfile.TemporaryDirectory(dir=library.LIBRARY, prefix=".writing-"))
            )
            stack.enter_context(locked_dir(tmp))
            if pair(path / "library" / key, key, tmp)[0] != expected or pair(tmp, key)[0] != expected:
                raise ValueError("Saved run changed during restore")
            ready[key] = tmp
        records = {}
        for name, expected in missing["results"].items():
            source = path / "results" / name
            results.read_file(source)
            raw = source.read_bytes()
            if len(raw) != expected["size"] or hashlib.sha256(raw).hexdigest() != expected["sha256"]:
                raise ValueError("Saved results changed during restore")
            records[name] = raw
        for key, tmp in ready.items():
            tmp.rename(library.LIBRARY / key)
            sync_dir(library.LIBRARY)
        for name, raw in records.items():
            atomic_bytes(results.FOLDER / name, raw)


def restore(path, *, dry_run=False):
    meta = verified(path)
    with lock_state(write=not dry_run):
        missing = plan_restore(meta)
        if not dry_run:
            publish(path, missing)
        return {
            **summary(meta),
            "dry_run": dry_run,
            "new_runs": len(missing["library"]),
            "new_starts": sum("run.vxpt" not in files for files in missing["library"].values()),
            "new_result_sets": len(missing["results"]),
            "new_bytes": size_of(missing),
        }
