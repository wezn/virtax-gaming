"""Offline copies of explicitly saved games and reports. Never copy worker leases or links."""

import contextlib
import hashlib
import json
import os
import re
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from . import history, library, results
from .storage import (
    LOCAL,
    atomic_bytes,
    atomic_json,
    directory,
    gib_setting,
    locked_dir,
    private,
    record_count,
    regular,
    sync_dir,
)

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


def record_types():
    # Checks share the results lock but have a separate quota. Keep their
    # backup directory optional so older backups require no migration.
    return (
        ("results", results.FOLDER, results.read_file, results.MAX_SETS),
        ("checks", results.FOLDER / "checks", history.read_file, history.MAX_RUNS),
    )


def scan(home, *, dest=None, include_library=True):
    """Measure every file, checking the original per-save checksums as well."""
    live = dest is not None
    runs = names(home / "library", library.KEY, live=live) if include_library else []
    records = []
    for kind, folder, read_file, _ in record_types():
        source = folder if live else home / kind
        if kind == "checks" and not source.exists() and not source.is_symlink():
            continue
        files = names(source, results.KEY + r"\.json", live=live)
        if kind == "checks" and not live and not files:
            raise ValueError(f"Invalid number of saved {kind} in backup")
        records.extend((kind, source / name, read_file) for name in files)
    if not runs and not records:
        if not include_library:
            raise ValueError("No saved results or test reports to back up")
        raise ValueError("No saved games or results to back up")
    if dest:
        # Avoid starting a multi-GiB copy that cannot fit. Recheck as it streams.
        size = sum(path.lstat().st_size for _, path, _ in records)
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
    for kind, path, read_file in records:
        read_file(path)
        if dest and kind not in measured:
            directory(dest / kind)
        measured.setdefault(kind, {})[path.name] = stamp(path, dest / kind / path.name if dest else None)
    return measured


def sizes(data):
    yield library.LIBRARY, sum(f["size"] for group in data["library"].values() for f in group.values())
    for kind, folder, *_ in record_types():
        yield folder, sum(f["size"] for f in data.get(kind, {}).values())


def size_of(data):
    return sum(amount for _, amount in sizes(data))


def summary(data):
    return {
        "created": data["created"],
        "runs": len(data["library"]),
        "saved_starts": sum("run.vxpt" not in files for files in data["library"].values()),
        "result_sets": len(data["results"]),
        "checks": len(data.get("checks", {})),
        "bytes": size_of(data),
        "legacy_runs": data["legacy_runs"],
        "metadata_sha256": data["metadata_sha256"],
    }


def space(folder, size):
    if size and shutil.disk_usage(folder).free < size + gib_setting("PTM_RESERVE_GIB", 4):
        raise library.StorageFull("Not enough disk space above PTM_RESERVE_GIB")


@contextlib.contextmanager
def lock_state(*, write=False, include_library=True, include_results=True):
    # Lock all visible pairs too. Relabel and delete hold the individual directory lock.
    with contextlib.ExitStack() as stack:
        paths = [LOCAL]
        if include_library:
            paths.append(library.LIBRARY)
        if include_results:
            paths.append(results.FOLDER)
        for path in paths:
            if write:
                directory(path)
            elif not path.exists() and not path.is_symlink():
                continue
            private(path)
            if path != LOCAL:
                stack.enter_context(locked_dir(path, shared=not write))
        if include_library:
            for key in names(library.LIBRARY, library.KEY, live=True):
                stack.enter_context(locked_dir(library.LIBRARY / key, shared=True))
        yield


def create(path, *, results_only=False):
    check_root(path)
    if path.exists():
        raise ValueError("Choose a new, unused backup directory")
    temp = Path(tempfile.mkdtemp(dir=path.parent, prefix=".ptm-backup-"))
    try:
        directory(temp / "library")
        directory(temp / "results")
        with lock_state(include_library=not results_only):
            measured = scan(LOCAL, dest=temp, include_library=not results_only)
        meta = {"format": FORMAT, "created": datetime.now(UTC).isoformat(), **measured}
        meta["metadata_sha256"] = library.fingerprint(meta)
        for sub in ("results", "library", "checks"):
            if sub in measured:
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


def verified(path, *, digest=None):
    check_root(path)
    private(path)
    manifest = path / MANIFEST
    required = {"library", "results", MANIFEST}
    if (
        {p.name for p in path.iterdir()} not in (required, required | {"checks"})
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
        if digest is not None and digest != meta["metadata_sha256"]:
            raise ValueError("Backup metadata does not match the supplied SHA-256")
        actual = {"format": FORMAT, "created": meta["created"], **scan(path)}
        if library.fingerprint(actual) != meta["metadata_sha256"]:
            raise ValueError("Backup contents do not match the manifest")
    except RecursionError as exc:
        raise ValueError("Invalid backup manifest") from exc
    return meta


def inventory(path, meta):
    """Keep the listing useful without printing player names, notes or private labels."""
    runs, batches, checks = [], [], []
    for key, files in sorted(meta["library"].items()):
        saved = library.Archive.read_directory(path / "library" / key, key)
        runs.append(
            {
                "id": key,
                "kind": "start" if saved.start_only else "run",
                "saved": saved.meta["saved"],
                "bytes": sum(item["size"] for item in files.values()),
            }
        )
    for name in sorted(meta["results"]):
        batch = results.read_file(path / "results" / name)
        batches.append(
            {"id": Path(name).stem, "saved": batch["saved"], "reports": len(batch["data"]["reports"])}
        )
    for name in sorted(meta.get("checks", {})):
        report = history.read_file(path / "checks" / name)
        checks.append(
            {
                "id": report["id"],
                "started": report["started"],
                "status": report["status"],
                "result_ids": report["result_id"].split(","),
            }
        )
    return {"runs": runs, "result_sets": batches, "checks": checks}


def selection(meta, *, results_only, run_ids, result_ids, check_ids):
    """Select exact IDs from a fully verified manifest. Never follow links to private notes."""
    if results_only:
        if run_ids or result_ids or check_ids:
            raise ValueError("Use --results-only or select individual IDs")
        if not meta["results"] and not meta.get("checks"):
            raise ValueError("No saved results or test reports in this backup")
        return {"library": {}, "results": meta["results"], "checks": meta.get("checks", {})}
    if not (run_ids or result_ids or check_ids):
        return meta
    chosen = {}
    for kind, ids in (("library", run_ids), ("results", result_ids), ("checks", check_ids)):
        available = meta.get(kind, {})
        chosen[kind] = {}
        for key in ids:
            name = key if kind == "library" else key + ".json"
            if name not in available:
                raise ValueError(f"Unknown {kind} ID. Use verify-backup --list for exact IDs.")
            chosen[kind][name] = available[name]
    return chosen


def location(folder):
    while not folder.exists():
        folder = folder.parent
    return folder


def plan_restore(meta):
    """Reject the entire operation up front if any existing ID differs or a quota would fail."""
    missing = {"library": {}, "results": {}, "checks": {}}
    for name, files in meta["library"].items():
        path = library.LIBRARY / name
        if not path.exists() and not path.is_symlink():
            missing["library"][name] = files
        elif pair(path, name)[0] != files:
            raise ValueError(f"Existing saved run {name} differs. No files replaced.")
    for kind, folder, read_file, limit in record_types():
        if not meta.get(kind):
            continue
        if folder.exists() or folder.is_symlink():
            private(folder)
        for name, record in meta[kind].items():
            path = folder / name
            if not path.exists() and not path.is_symlink():
                missing[kind][name] = record
            else:
                read_file(path)
                if stamp(path) != record:
                    raise ValueError(f"Existing saved {kind} {path.stem} differ. No files replaced.")
        if missing[kind] and (record_count(folder) if folder.exists() else 0) + len(missing[kind]) > limit:
            label = "result set" if kind == "results" else "test report"
            raise library.StorageFull(f"Restored {kind} would exceed the {label} limit")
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
    volumes = {}
    for folder, amount in sizes(missing):
        if amount:
            parent = location(folder)
            dev = parent.stat().st_dev
            volumes[dev] = (parent, amount + volumes.get(dev, (parent, 0))[1])
    for parent, amount in volumes.values():
        space(parent, amount)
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
        for kind, folder, read_file, _ in record_types():
            for name, expected in missing[kind].items():
                source = path / kind / name
                read_file(source)
                raw = source.read_bytes()
                if len(raw) != expected["size"] or hashlib.sha256(raw).hexdigest() != expected["sha256"]:
                    raise ValueError(f"Saved {kind} changed during restore")
                records[folder / name] = raw
        if missing["checks"]:
            history.folder()
            sync_dir(results.FOLDER)
        for key, tmp in ready.items():
            tmp.rename(library.LIBRARY / key)
            sync_dir(library.LIBRARY)
        for target, raw in records.items():
            atomic_bytes(target, raw)


def restore(
    path, *, dry_run=False, digest=None, results_only=False, run_ids=(), result_ids=(), check_ids=()
):
    meta = verified(path, digest=digest)
    chosen = selection(
        meta, results_only=results_only, run_ids=run_ids, result_ids=result_ids, check_ids=check_ids
    )
    with lock_state(
        write=not dry_run,
        include_library=bool(chosen["library"]),
        include_results=bool(chosen["results"] or chosen.get("checks")),
    ):
        missing = plan_restore(chosen)
        if not dry_run:
            publish(path, missing)
        return {
            **summary(meta),
            "dry_run": dry_run,
            "selected_runs": len(chosen["library"]),
            "selected_result_sets": len(chosen["results"]),
            "selected_checks": len(chosen.get("checks", {})),
            "selected_bytes": size_of(chosen),
            "new_runs": len(missing["library"]),
            "new_starts": sum("run.vxpt" not in files for files in missing["library"].values()),
            "new_result_sets": len(missing["results"]),
            "new_checks": len(missing["checks"]),
            "new_bytes": size_of(missing),
        }
