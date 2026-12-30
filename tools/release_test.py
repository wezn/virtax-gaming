"""Rehearse an isolated install, failed upgrade, rollback and supervised crash recovery."""

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import tarfile
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from serve.game import ROOT, milliseconds
from serve.virtax import HOME
from tools.package import ARCHIVE_ROOT, pack
from tools.prove import ensure, save
from tools.stage import STAGE
from tools.walkthrough import port_pair
from tools.wheels import CACHE


def run(*args, expect=0, timeout=180):
    result = subprocess.run(args, timeout=timeout, capture_output=True, text=True)
    if expect is not None:
        ensure(
            result.returncode == expect,
            f"{Path(args[0]).name} exited {result.returncode}, expected {expect}. {result.stderr[-750:]}",
        )
    return result.stdout.strip()


def post(opener, listener, key, endpoint, **payload):
    req = Request(
        f"http://127.0.0.1:{listener}/api/{endpoint}",
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "Idempotency-Key": secrets.token_hex(16),
        },
    )
    with opener.open(req, timeout=120) as response:
        return json.load(response)


def return_and_restore(opener, cli, path, port, viewer, invitation, *, legacy=False):
    ticket = post(opener, viewer, urlsplit(invitation).fragment, "join")["ticket"]
    post(opener, viewer, ticket, "action", op="move", button=3)
    post(opener, viewer, ticket, "action", op="report", note="Test the supervised restart")
    room = json.loads(run(cli, "status"))["room"]
    (report,) = room["reports"]
    key = urlsplit(run(cli, "link")).fragment
    record = post(
        opener, port, key, "action", op="save-results", room=room["access"]["id"], reports=[report["id"]]
    )["id"]
    backup = path / "private-backup"
    before = path / "before.zip"
    after = path / "after.zip"
    run(cli, "export-results", record, before)
    # The upgrade rehearsal first runs this helper against an installed 0.4.0.
    flags = [] if legacy else ["--results-only"]
    meta = json.loads(run(cli, "backup", backup, *flags))
    ensure(
        meta["result_sets"] == 1 and meta == json.loads(run(cli, "verify-backup", backup)),
        "Installed backup verification failed",
    )
    restore = ["restore", backup]
    if not legacy:
        pin = ["--sha256", meta["metadata_sha256"]]
        listing = json.loads(run(cli, "verify-backup", backup, *pin, "--list"))["inventory"]
        ensure(listing["result_sets"][0]["id"] == record, "Backup listing is incomplete")
        restore.extend([*pin, "--result", record])
    run(cli, "forget-results", record)
    plan = json.loads(run(cli, *restore, "--dry-run"))
    ensure(plan["new_result_sets"] == 1 and not run(cli, "results"), "Restore dry run changed state")
    ensure(json.loads(run(cli, *restore)) == plan | {"dry_run": False}, "Restore failed")
    run(cli, "export-results", record, after)
    ensure(before.read_bytes() == after.read_bytes(), "Restored fixture changed")
    return report, record


def saved_check(opener, cli, path, port, record, selected, *, retain=False):
    key = urlsplit(run(cli, "link")).fragment
    state = json.loads(run(cli, "status"))
    check = post(
        opener,
        port,
        key,
        "action",
        op="run-tests",
        id=record,
        candidate=selected,
        build=state["selected"],
        version=state["source_version"],
        strict_pixels=True,
    )["id"]
    ensure(json.loads(run(cli, "status"))["check_run"]["passed"] == 1, "Installed replay failed")
    ensure(check in run(cli, "save-check", check), "Wrong saved report")
    ensure(check in run(cli, "history"), "No private test history")
    run(cli, "export-check", check, path / "installed.xml")
    run(cli, "export-check", check, path / "installed.xml", expect=2)
    if not retain:
        run(cli, "forget-check", check)
        ensure(not run(cli, "history"), "Retained deleted report")
    return check


def prepare_profile(source, path, hardware):
    port, viewer = port_pair()
    config = path / "config.toml"
    settings = (source / "deploy/studio.toml").read_text()
    for name, value in {
        "port": port,
        "viewer_port": viewer,
        "backend": "gpu" if hardware else "preview",
        "seats": 2,
        "ready_seconds": 30,
        "game": "neon-quay",
        "worker_home": str(HOME),
        "mesa_dir": str(STAGE),
    }.items():
        line = f"{name} = {json.dumps(value)}"
        settings = re.sub(rf"^{name} = .*", lambda _, line=line: line, settings, flags=re.M)
    config.write_text(settings)
    return config, settings, port, viewer


def wait_ready(opener, proc, state, port, viewer, previous=None):
    deadline = time.monotonic() + 180
    private = state / f"studio-{port}.key"
    while time.monotonic() < deadline:
        if proc and proc.poll() is not None:
            raise RuntimeError("Studio failed. Check the rehearsal log.")
        try:
            current = private.read_bytes()
            if current and current != previous:
                with opener.open(f"http://127.0.0.1:{viewer}/ready", timeout=2) as response:
                    if json.load(response)["ready"]:
                        return current
        except OSError:
            pass
        time.sleep(0.1)
    raise TimeoutError("Studio did not become ready")


def release_test(out, systemd=False, hardware=False, with_wheels=False, cache=CACHE, download=True):
    out.mkdir(exist_ok=True, parents=True)
    # Retain the disposable directory on failure for diagnosis and exact lease cleanup.
    path = Path(tempfile.mkdtemp(prefix="rehearsal-", dir=out)).resolve()
    print("Disposable install", path, flush=True)
    root = path / "instance"
    cli = root / "ptm"
    package = pack(path, with_wheels=with_wheels, cache=cache, download=download)
    raw = package.read_bytes()
    checksum = hashlib.sha256(raw).hexdigest()
    ensure(
        pack(path, with_wheels=with_wheels, cache=cache, download=False).read_bytes() == raw,
        "Release bytes changed on a second build",
    )
    ensure(
        package.with_suffix(".gz.sha256").read_text().split() == [checksum, package.name],
        "Wrong release checksum",
    )
    with tarfile.open(package) as archive:
        ensure(all(x.isfile() for x in archive), "Non-file in release")
        ensure(
            all(
                not re.search(r"(/\.local/|/workers/|/\.git/|/\.venv/|\.(key|log|vxpt)$)", x.name)
                for x in archive
            ),
            "Unexpected local state in release",
        )
        archive.extractall(path, filter="data")
    source = path / ARCHIVE_ROOT
    for name in ("LICENSE", "NOTICE"):
        ensure((source / name).read_bytes() == (ROOT / name).read_bytes(), f"Missing or altered {name}")
    ensure((source / "docs/stream.md").is_file(), "Stream checklist missing from release")
    local_links = 0
    for document in source.rglob("*.md"):
        for link in re.findall(r"\]\(([^ )]+)\)", document.read_text()):
            url = urlsplit(link)
            if url.scheme or url.netloc or not url.path:
                continue
            target = (document.parent / url.path).resolve()
            ensure(
                target.is_relative_to(source) and target.is_file(),
                f"Broken offline link in {document.name}: {link}",
            )
            local_links += 1
    config, settings, port, viewer = prepare_profile(source, path, hardware)
    install = ["/usr/bin/python3", source / "deploy/install.py", "--root", root, "--offline"]
    if with_wheels:
        install = ["env", f"XDG_CACHE_HOME={path}/empty-cache", *install]
    run(*install, "--config", config)
    first = run(cli, "version")
    ensure(first in package.name, "Different release activated")
    state = root / "state"
    canary = state / "release-canary"
    canary.write_text("preserved")
    key = state / "metrics.key"
    old_key = key.read_bytes()
    ensure(len(old_key) == 43 and key.stat().st_mode & 0o077 == 0, "Monitoring key permissions")
    ensure(root.stat().st_mode & 0o077 == 0, "Install permissions")
    if with_wheels:
        wheels = sorted((source / "wheelhouse").glob("*.whl"))
        ensure(wheels and not (path / "empty-cache/uv").exists(), "Expected a cache-free install")
        wheel = wheels[0]
        saved = wheel.read_bytes()
        wheel.write_bytes(saved[:-1])
        run(*install, expect=1)
        wheel.write_bytes(saved)
        ensure(run(cli, "version") == first, "Corrupt wheel replaced a good release")
    # Change a document in the disposable release. A stale manifest must fail.
    note = "docs/deploy.md"
    doc = source / note
    doc.write_text(doc.read_text() + "\nRelease rehearsal.\n")
    run(*install, expect=1)
    ensure(run(cli, "version") == first, "Corrupt release replaced a good one")
    manifest = source / "release.json"
    meta = json.loads(manifest.read_text())
    meta["files"][note] = hashlib.sha256(doc.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(meta, sort_keys=True, indent=2) + "\n")
    profile = root / "studio.toml"
    profile.write_text(settings.replace("seats = 2", "seats = 0"))
    run(*install, expect=1)
    ensure(run(cli, "version") == first, "Release activated with invalid config")
    profile.write_text(settings)
    run(*install)
    second = run(cli, "version")
    ensure(second != first, "Upgrade inactive")
    usage = run(cli, "--help")
    ensure(
        all(
            name in usage
            for name in (
                "start",
                "version",
                "rollback",
                "preflight",
                "check-viewer",
                "lobby-qr",
                "backup",
                "new-game",
                "recover-results",
            )
        ),
        "Installed help incomplete",
    )
    ensure("usage: ptm rollback" in run(cli, "rollback", "--help"), "Missing rollback help")
    run(cli, "rollback", "unexpected", expect=2)
    ensure(run(cli, "version") == second, "Help or invalid argument changed the release")
    run(cli, "rollback")
    ensure(run(cli, "version") == first, "Rollback inactive")
    project = path / "Starter build"
    instructions = run(cli, "new-game", project, "--title", "First stream")
    ensure("stage-game" in instructions and str(cli) in instructions, "Wrong installed instructions")
    run("make", "-C", project, "check", f"PTM={cli}")
    ensure((project / "build/tests.xml").is_file(), "Installed starter test failed")
    ensure(run(cli, "version") == first, "Generating a project changed the release")
    preflight = run(cli, "preflight")
    if hardware:
        ensure("New room budget for 2 seats" in preflight, "Preflight ignored the configured capacity")
    run(cli, "clean")
    ensure(
        canary.read_text() == "preserved"
        and key.read_bytes() == old_key
        and profile.read_text() == settings,
        "Existing state or settings lost during activation",
    )
    print("Checksums, failed upgrades, successful upgrade, rollback and private state verified", flush=True)
    unit = "ptm-rehearsal-" + secrets.token_hex(7) + ".service"
    unit_file = root / "play-this-moment.service"
    result = {
        "timestamp": datetime.now(UTC).isoformat(),
        "hardware": hardware,
        "systemd": systemd,
        "release": first,
        "sha256": checksum,
        "bytes": len(raw),
        "repeatable": True,
        "offline_document_links": local_links,
        "starter_project_verified": True,
        "corrupt_upgrade_refused": True,
        "bad_profile_refused": True,
        "rollback": True,
        "preserved_state": True,
        "embedded_wheels": len(wheels) if with_wheels else 0,
    }
    opener = build_opener(ProxyHandler({}))

    proc = None
    with (path / "studio.log").open("w") as log:
        try:
            start = time.monotonic()
            if systemd:
                run("systemd-analyze", "--user", "verify", unit_file.resolve())
                # Apply the real ExecStartPre steps and service restrictions to a throwaway unit.
                props = [
                    "--property=" + line
                    for line in unit_file.read_text()
                    .split("[Service]")[1]
                    .split("[Install]")[0]
                    .splitlines()
                    if line and not line.startswith(("Type=", "ExecStart="))
                ]
                run(
                    "systemd-run",
                    "--user",
                    "--unit=" + unit,
                    "--collect",
                    "--service-type=notify",
                    *props,
                    cli,
                    "start",
                    timeout=750,
                )
            else:
                proc = subprocess.Popen([cli, "start"], stdout=log, stderr=subprocess.STDOUT)
            creator = wait_ready(opener, proc, state, port, viewer)
            result["startup_ms"] = milliseconds(start)
            health = json.loads(run(cli, "health"))
            ensure(
                health["ready"]
                and health["results_slots_free"] == 256
                and health["history_slots_free"] == 128
                and not health["storage_warnings"],
                "Startup or storage check failed",
            )
            result["viewer_check"] = json.loads(run(cli, "check-viewer"))
            ensure(
                result["viewer_check"]["ready"] and result["viewer_check"]["transport"] == "loopback",
                "Local viewer check failed",
            )
            run(cli, "check-viewer", "--require-https", expect=2)
            no_wall = json.loads(run(cli, "check-viewer", "--require-stream-view", expect=1))
            ensure(not no_wall["ready"] and no_wall["stream_views"] == 0, "Missing stream view undetected")
            run(cli, "rollback", expect=2)
            run(*install, expect=1)
            available = json.loads(run(cli, "games"))
            candidate = path / "staging-candidate"
            shutil.copytree(source / ".build/startrail", candidate)
            manifest = candidate / "moment.json"
            manifest.write_text(manifest.read_text() + "\n")
            selected = run(cli, "stage-game", candidate).split()[-1]
            shutil.rmtree(candidate)
            ensure(selected in run(cli, "staged"), "Installed launcher staged the wrong game")
            ensure(available["selected"] != selected, "Unexpected startup game")
            run(cli, "switch-game", selected[:12], timeout=900)
            ensure(json.loads(run(cli, "games"))["selected"] == selected, "Failed to change games")
            run(cli, "unstage-game", selected[:12], expect=2)
            run(cli, "unstage-game", selected[:12], "--offline", expect=2)
            result["selected_game"] = "Startrail"
            result["live_build_staged"] = True
            lobby = run(cli, "lobby")
            ensure(run(cli, "share", "--lobby") == lobby, "One-step listing returned the wrong link")
            run(cli, "lobby-qr", "off")
            run(cli, "lobby-qr", "on", expect=2)
            ensure(json.loads(run(cli, "status"))["lobby"]["listed"], "Missing installed lobby listing")
            result["one_step_listing"] = True
            invitation = run(cli, "share")
            ensure(invitation.startswith(f"http://127.0.0.1:{viewer}/play#"), "Wrong viewer address")
            request = Request(
                f"http://127.0.0.1:{port}/metrics", headers={"Authorization": "Bearer " + old_key.decode()}
            )
            with opener.open(request, timeout=3) as response:
                ensure(b"ptm_room_active 1.0" in response.read(), "Metrics authentication")
            room = json.loads(run(cli, "status"))["room"]
            ensure(room["ready_seconds"] == 30, "Launcher did not apply the queue policy")
            run(cli, "auto-results", "on")
            ensure(json.loads(run(cli, "status"))["room"]["collection"]["enabled"], "No automatic saves")
            ensure(len(room["seats"]) == 2 and "invite" not in room, "Wrong seat count or status leaked")
            report, record = return_and_restore(opener, cli, path, port, viewer, invitation)
            result["results_round_trip"] = True
            wall = run(cli, "wall")
            run(cli, "rekey", "wall")
            ensure(run(cli, "wall") != wall, "OBS rotation failed")
            run(cli, "rekey", "all")
            creator = wait_ready(opener, proc, state, port, viewer, creator)
            rotated = json.loads(run(cli, "status"))["room"]
            ensure(
                rotated["access"]["paused"] and rotated["start"] == room["start"],
                "Full link reset did not preserve and pause this room",
            )
            run(cli, "resume")
            result["rotation_verified"] = True
            result["seats"] = 2
            result["upgrade_while_live_refused"] = True
            print(
                "Live release, viewer health, room, monitoring credentials and activation lock verified",
                flush=True,
            )
            if systemd:
                pinned = run(cli, "lobby", "--keep")
                run(cli, "list-room")
                run(cli, "close-lobby", "--offline", expect=2)
                ensure(json.loads(run(cli, "status"))["lobby"]["listed"], "Lobby setup failed")
                start = time.monotonic()
                run("systemctl", "--user", "kill", "--kill-whom=main", "--signal=SIGKILL", unit)
                wait_ready(opener, proc, state, port, viewer, creator)
                result["restart_ms"] = milliseconds(start)
                ensure(
                    run("systemctl", "--user", "show", unit, "-p", "NRestarts", "--value") == "1",
                    "Unexpected restart count",
                )
                restarted = json.loads(run(cli, "status"))
                ensure(
                    restarted["lobby"]["kept"]
                    and not restarted["lobby"]["listed"]
                    and run(cli, "lobby") == pinned
                    and urlsplit(pinned).fragment not in json.dumps(restarted),
                    "Restart did not restore only the waiting link",
                )
                run(cli, "close-lobby")
                ensure(not list(state.glob("lobby-*.json")), "Kept a revoked link")
                result["waiting_link_recovered"] = True
                after = restarted["room"]
                if hardware:
                    ensure(
                        after["recovered"]
                        and after["collection"]["enabled"]
                        and restarted["selected"] == selected
                        and after["start"]["sha"] == room["start"]["sha"]
                        and after["access"]["private"]
                        and after["access"]["paused"],
                        "Supervised restart lost the protected room",
                    )
                    result["room_recovered"] = True
                    (recovered,) = after["reports"]
                    ensure(
                        recovered["id"] == report["id"]
                        and recovered["handoff"]["sha"] == report["handoff"]["sha"]
                        and recovered["note"] == report["note"],
                        "Supervised restart lost the submitted game",
                    )
                    result["return_recovered"] = True
                else:
                    ensure(
                        after is None and restarted["selected"] == available["selected"],
                        "Software session persisted",
                    )
                ensure("Startrail" in run(cli, "results"), "Restart lost saved results")
                result["new_creator_key"] = True
                print("Systemd restarted the studio with new credentials", flush=True)
            if not systemd or hardware:
                saved = run(cli, "save-end", timeout=240).split()[-1]
                ensure(saved in run(cli, "results"), "Missing final installed result set")
                result["final_save_verified"] = True
            saved_check(opener, cli, path, port, record, selected)
            result["saved_report_verified"] = True
            if hardware:
                current = json.loads(run(cli, "status"))["source"]
                prepared = run(cli, "save-start", "Installed start", timeout=240).split()[-1]
                ensure(prepared in run(cli, "saved"), "Missing installed start")
                run(cli, "verify", prepared, timeout=240)
                run(cli, "use-start", prepared, timeout=240)
                reopened = json.loads(run(cli, "status"))["source"]
                ensure(
                    current["sha"] == reopened["sha"] and current["process"] == reopened["process"],
                    "Installed starting position changed",
                )
                run(cli, "forget", prepared)
                result["saved_start_verified"] = True
            run(cli, "stop", timeout=240)
            if proc:
                ensure(proc.wait(timeout=30) == 0, "Studio failed on exit")
        finally:
            if systemd:
                run("systemctl", "--user", "stop", unit, expect=None, timeout=320)
            if proc and proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=240)
            run(cli, "clean")
    run(cli, "unstage-game", selected[:12], "--offline")
    ensure(not run(cli, "staged"), "Installed launcher retained the staged copy")
    if hardware:
        run(cli, "prove", timeout=600)
        proof = json.loads((state / "proof/proof.json").read_bytes())
        ensure(
            not any(proof["remaining"].values()) and run(cli, "version") == first,
            "Installed proof changed release files or leaked a worker resource",
        )
        result["proof_verified"] = True
    ensure(not list((state / "workers").glob("ptm-*")), "Leftover resources in rehearsal state")
    ensure(not list(state.glob("studio-*.key")), "Leftover studio secret")
    result["clean_shutdown"] = True
    shutil.rmtree(path)
    save(out / "release.json", result)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--systemd", action="store_true", help="Start and crash a temporary user service")
    parser.add_argument("--hardware", action="store_true", help="Use the local GPU worker")
    parser.add_argument("--with-wheels", action="store_true", help="Test with an empty package cache")
    parser.add_argument("--wheel-cache", type=Path, default=CACHE)
    parser.add_argument("--no-download", action="store_true")
    parser.add_argument("--out", type=Path, default=ROOT / ".build/release-test")
    args = parser.parse_args()
    if args.no_download and not args.with_wheels:
        parser.error("--no-download requires --with-wheels")
    release_test(
        args.out, args.systemd, args.hardware, args.with_wheels, args.wheel_cache, not args.no_download
    )
