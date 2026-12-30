"""Exercise two real offline releases in one disposable installation, with optional GPU recovery."""

import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

from serve.game import ROOT, milliseconds
from tools.package import ARCHIVE_ROOT, pack
from tools.prove import ensure, save
from tools.release_test import post, prepare_profile, return_and_restore, run, saved_check, wait_ready
from tools.wheels import CACHE


def unpack(package, trusted_sha256, dest):
    raw = package.read_bytes()
    if (
        not re.fullmatch("[0-9a-f]{64}", trusted_sha256)
        or hashlib.sha256(raw).hexdigest() != trusted_sha256
    ):
        raise ValueError("Offline archive does not match the trusted checksum")
    # Releases through 0.6.1 use the original name. Never mix roots in one archive.
    prefix = None
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        seen = set()
        for entry in archive:
            name = Path(entry.name)
            if len(name.parts) < 2 or name.parts[0] not in (ARCHIVE_ROOT, "play-this-moment"):
                raise ValueError("Unexpected file in offline release")
            if prefix is None:
                prefix = name.parts[0]
            if not entry.isfile() or name.parts[0] != prefix or ".." in name.parts or name in seen:
                raise ValueError("Unexpected file in offline release")
            seen.add(name)
        if prefix is None:
            raise ValueError("Empty offline release")
        archive.extractall(dest, filter="data")
    source = dest / prefix
    if "wheel_python" not in json.loads((source / "release.json").read_bytes()):
        raise ValueError("Use an offline archive with embedded wheels")
    return source


def upgrade(previous, checksum, out, *, hardware=False, cache=CACHE):
    start = time.monotonic()
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=out, prefix="upgrade-")).resolve()
    print("Disposable installation", work, flush=True)
    old = unpack(previous, checksum, work / "old")
    package = pack(work / "archives", with_wheels=True, cache=cache, download=False)
    new_digest = hashlib.sha256(package.read_bytes()).hexdigest()
    new = unpack(package, new_digest, work / "new")
    ensure(checksum != new_digest, "Choose a different previous release")
    root = work / "instance"
    cli = root / "ptm"
    state = root / "state"
    config, settings, port, viewer = prepare_profile(old, work, hardware)
    opener = build_opener(ProxyHandler({}))
    credentials = set()
    result = {
        "timestamp": datetime.now(UTC).isoformat(),
        "hardware": hardware,
        "previous_sha256": checksum,
        "candidate_sha256": new_digest,
        "start_ms": [],
    }

    def install(source, *extra):
        run(
            "env",
            f"XDG_CACHE_HOME={work}/empty-cache",
            "/usr/bin/python3",
            source / "deploy/install.py",
            "--offline",
            "--root",
            root,
            *extra,
            timeout=300,
        )
        ensure(not (work / "empty-cache/uv").exists(), "Installation relied on a package cache")
        return run(cli, "version")

    @contextlib.contextmanager
    def running(name, *, suspend=False):
        run(cli, "clean")
        run(cli, "preflight")
        begin = time.monotonic()
        with (work / (name + ".log")).open("w") as log:
            proc = subprocess.Popen([cli, "start"], stdout=log, stderr=subprocess.STDOUT)
            try:
                credential = wait_ready(opener, proc, state, port, viewer)
                ensure(credential not in credentials, "Creator credentials were reused")
                credentials.add(credential)
                result["start_ms"].append(milliseconds(begin))
                ensure(json.loads(run(cli, "check-viewer"))["ready"], "Viewer site unavailable")
                yield
                run(cli, "suspend" if suspend else "stop", timeout=300)
                ensure(proc.wait(timeout=300) == 0, "Studio did not shut down cleanly")
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=300)
        ensure(not list(state.glob("studio-*.key")), "Retained creator credential")

    def status():
        return json.loads(run(cli, "status"))

    def act(op, **data):
        return post(opener, port, urlsplit(run(cli, "link")).fragment, "action", op=op, **data)

    def check_room(before):
        current = status()
        room = current["room"]
        ensure(
            room["recovered"]
            and room["access"]["private"]
            and room["access"]["paused"]
            and current["selected"] == staged,
            "Recovery reopened the wrong game or allowed joins",
        )
        ensure(
            room["start"]["sha"] == before["start"]["sha"] == current["source"]["sha"],
            "Starting frame changed during recovery",
        )
        (original,) = before["reports"]
        (returned,) = room["reports"]
        ensure(
            all(original[k] == returned[k] for k in ("id", "author", "note", "route", "when"))
            and original["handoff"]["sha"] == returned["handoff"]["sha"],
            "Submission changed",
        )
        act("take", id=returned["id"])
        ensure(status()["inspection"]["sha"] == original["handoff"]["sha"], "Takeover changed")
        act("back")

    first = install(old, "--config", config)
    result["previous"] = first
    metrics = (state / "metrics.key").read_bytes()
    with running("before", suspend=hardware):
        source = shutil.copytree(old / ".build/startrail", work / "developer-copy")
        manifest = source / "moment.json"
        manifest.write_text(manifest.read_text().replace("Startrail", "Startrail Workshop"))
        staged = run(cli, "stage-game", source).split()[-1]
        shutil.rmtree(source)
        run(cli, "switch-game", staged)
        invitation = run(cli, "share")
        report, record = return_and_restore(opener, cli, work, port, viewer, invitation, legacy=True)
        before = status()["room"]
        if hardware:
            act("take", id=report["id"])
            act("keep", id=report["id"])
            act("back")
            run(cli, "verify", report["id"])
        else:
            ensure(run(cli, "save-end").endswith(record), "Saved batch changed before upgrade")
    print("Previous release staged the game, kept the return and verified a backup.", flush=True)

    second = install(new)
    ensure(first != second and second in package.name, "Upgrade did not activate the candidate")
    result["candidate"] = second
    backup = work / "private-backup"
    old_summary = json.loads(run(cli, "verify-backup", backup))
    ensure(old_summary["result_sets"] == 1 and old_summary["checks"] == 0, "Old backup rejected")
    run(cli, "forget-results", record)
    if hardware:
        prefix = run(cli, "recoveries").split()[0]
        ensure(
            run(cli, "recover-results", prefix).endswith(record), "Legacy offline recovery changed results"
        )
        run(cli, "export-results", record, work / "recovered.zip")
        ensure(
            (work / "after.zip").read_bytes() == (work / "recovered.zip").read_bytes(),
            "Legacy recovery changed the fixture",
        )
        run(cli, "verify", report["id"])
        # The freshly recovered file has a different save time. Restore retains
        # stricter byte-for-byte equality, including this private metadata.
        run(cli, "forget-results", record)
        result.update(legacy_offline_recovery=True, previous_saved_pair_verified=True)
    restore = ["restore", backup, "--sha256", old_summary["metadata_sha256"], "--result", record]
    ensure(json.loads(run(cli, *restore))["new_result_sets"] == 1, "Old backup restore failed")
    ensure(json.loads(run(cli, "restore", backup))["new_result_sets"] == 0, "Duplicate restore")
    run(cli, "export-results", record, work / "upgraded.zip")
    ensure((work / "after.zip").read_bytes() == (work / "upgraded.zip").read_bytes(), "ZIP changed")
    with running("upgraded", suspend=hardware):
        if hardware:
            check_room(before)
            ensure(run(cli, "save-end").endswith(record), "Reopened batch changed")
            result["protected_upgrade"] = True
        else:
            run(cli, "switch-game", staged)
        check = saved_check(opener, cli, work, port, record, staged, retain=True)
        if hardware:
            original = status()["source"]
            saved = run(cli, "save-start", "Warm-up puzzle").split()[-1]
            invite = urlsplit(run(cli, "share")).fragment
            ticket = post(opener, viewer, invite, "join")["ticket"]
            post(opener, viewer, ticket, "action", op="move", button=2)
            post(opener, viewer, ticket, "action", op="report", note="Keep across rollback")
            second_room = status()["room"]
    print("Upgrade recovered the original results and ran the saved test on the staged game.", flush=True)

    run(cli, "rollback")
    ensure(run(cli, "version") == first, "Rollback did not activate the original release")
    with running("reverted"):
        if hardware:
            check_room(second_room)
            restored = run(cli, "save-end").split()[-1]
            ensure(restored != record and restored in run(cli, "results"), "Rollback lost the second batch")
            result["protected_rollback"] = True
        else:
            run(cli, "switch-game", staged)
        run(cli, "export-results", record, work / "rollback.zip")
        ensure(
            (work / "after.zip").read_bytes() == (work / "rollback.zip").read_bytes(),
            "Rollback changed ZIP",
        )
    ensure(install(new) == second, "Failed to reactivate the upgraded release")
    with running("again"):
        ensure(check in run(cli, "history"), "Rollback erased test history")
        run(cli, "export-check", check, work / "again.xml")
        ensure((work / "again.xml").read_bytes() == (work / "installed.xml").read_bytes(), "JUnit changed")
        run(cli, "switch-game", staged)
        if hardware:
            run(cli, "verify", report["id"])
            run(cli, "verify", saved)
            run(cli, "use-start", saved)
            source = status()["source"]
            ensure(all(source[key] == original[key] for key in ("sha", "process")), "Start changed")
            run(cli, "forget", report["id"])
            run(cli, "forget", saved)
            result["named_start_reopened"] = True
    run(cli, "clean")
    ensure(not run(cli, "recoveries") and not list((state / "workers").glob("ptm-*")), "Leaked session")
    ensure(
        metrics == (state / "metrics.key").read_bytes() and settings == (root / "studio.toml").read_text(),
        "Upgrade changed credentials or settings",
    )
    result.update(
        staged_build=True,
        backup_compatible=True,
        identical_test_zip=True,
        identical_junit=True,
        rollback=True,
        reactivation=True,
        settings_preserved=True,
        fresh_creator_keys=len(credentials),
        clean_shutdown=True,
        elapsed_ms=milliseconds(start),
    )
    save(out / "upgrade.json", result)
    shutil.rmtree(work)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path, help="Trusted earlier offline archive")
    parser.add_argument("--sha256", required=True, help="Trusted SHA-256 of that earlier release")
    parser.add_argument("--hardware", action="store_true", help="Also recover real protected GPU rooms")
    parser.add_argument("--wheel-cache", type=Path, default=CACHE)
    parser.add_argument("--out", type=Path, default=ROOT / ".build/upgrade-test")
    args = parser.parse_args()
    upgrade(args.previous, args.sha256, args.out, hardware=args.hardware, cache=args.wheel_cache)
