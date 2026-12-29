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
from urllib.request import ProxyHandler, Request, build_opener

from serve.game import ROOT, milliseconds
from serve.virtax import HOME
from tools.package import pack
from tools.prove import ensure, save
from tools.stage import STAGE
from tools.walkthrough import port_pair


def run(*args, expect=0, timeout=180):
    result = subprocess.run(args, timeout=timeout, capture_output=True, text=True)
    if expect is not None:
        ensure(
            result.returncode == expect,
            f"{Path(args[0]).name} exited {result.returncode}, expected {expect}. {result.stderr[-750:]}",
        )
    return result.stdout.strip()


def release_test(out, systemd=False, hardware=False):
    out.mkdir(exist_ok=True, parents=True)
    # Retain the disposable directory on failure for diagnosis and exact lease cleanup.
    path = Path(tempfile.mkdtemp(prefix="rehearsal-", dir=out)).resolve()
    print("Disposable install", path, flush=True)
    root = path / "instance"
    cli = root / "ptm"
    package = pack(path)
    raw = package.read_bytes()
    checksum = hashlib.sha256(raw).hexdigest()
    ensure(pack(path).read_bytes() == raw, "Release bytes changed on a second build")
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
    source = path / "play-this-moment"
    port, viewer = port_pair()
    config = path / "config.toml"
    settings = (source / "deploy/studio.toml").read_text()
    for name, value in {
        "port": port,
        "viewer_port": viewer,
        "backend": "gpu" if hardware else "preview",
        "seats": 2,
        "game": "startrail",
        "worker_home": str(HOME),
        "mesa_dir": str(STAGE),
    }.items():
        line = f"{name} = {json.dumps(value)}"
        settings = re.sub(rf"^{name} = .*", lambda _, line=line: line, settings, flags=re.M)
    config.write_text(settings)
    install = ["/usr/bin/python3", source / "deploy/install.py", "--root", root, "--offline"]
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
            for name in ("start", "version", "rollback", "preflight", "check-viewer", "backup")
        ),
        "Installed help incomplete",
    )
    ensure("usage: ptm rollback" in run(cli, "rollback", "--help"), "Missing rollback help")
    run(cli, "rollback", "unexpected", expect=2)
    ensure(run(cli, "version") == second, "Help or invalid argument changed the release")
    run(cli, "rollback")
    ensure(run(cli, "version") == first, "Rollback inactive")
    run(cli, "preflight")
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
        "corrupt_upgrade_refused": True,
        "bad_profile_refused": True,
        "rollback": True,
        "preserved_state": True,
    }
    opener = build_opener(ProxyHandler({}))

    def wait_ready(previous=None):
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
            creator = wait_ready()
            result["startup_ms"] = milliseconds(start)
            ensure(json.loads(run(cli, "health"))["ready"], "Startup failed")
            result["viewer_check"] = json.loads(run(cli, "check-viewer"))
            ensure(
                result["viewer_check"]["ready"] and result["viewer_check"]["transport"] == "loopback",
                "Local viewer check failed",
            )
            run(cli, "check-viewer", "--require-https", expect=2)
            run(cli, "rollback", expect=2)
            run(*install, expect=1)
            invitation = run(cli, "share")
            ensure(invitation.startswith(f"http://127.0.0.1:{viewer}/play#"), "Wrong viewer address")
            request = Request(
                f"http://127.0.0.1:{port}/metrics", headers={"Authorization": "Bearer " + old_key.decode()}
            )
            with opener.open(request, timeout=3) as response:
                ensure(b"ptm_room_active 1.0" in response.read(), "Metrics authentication")
            room = json.loads(run(cli, "status"))["room"]
            ensure(len(room["seats"]) == 2 and "invite" not in room, "Wrong seat count or status leaked")
            wall = run(cli, "wall")
            run(cli, "rekey", "wall")
            ensure(run(cli, "wall") != wall, "OBS rotation failed")
            run(cli, "rekey", "all")
            creator = wait_ready(creator)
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
                start = time.monotonic()
                run("systemctl", "--user", "kill", "--kill-whom=main", "--signal=SIGKILL", unit)
                wait_ready(creator)
                result["restart_ms"] = milliseconds(start)
                ensure(
                    run("systemctl", "--user", "show", unit, "-p", "NRestarts", "--value") == "1",
                    "Unexpected restart count",
                )
                after = json.loads(run(cli, "status"))["room"]
                if hardware:
                    ensure(
                        after["recovered"]
                        and after["start"]["sha"] == room["start"]["sha"]
                        and after["access"]["private"]
                        and after["access"]["paused"],
                        "Supervised restart lost the protected room",
                    )
                    result["room_recovered"] = True
                else:
                    ensure(after is None, "Software session persisted")
                result["new_creator_key"] = True
                print("Systemd restarted the studio with new credentials", flush=True)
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
    parser.add_argument("--out", type=Path, default=ROOT / ".build/release-test")
    args = parser.parse_args()
    release_test(args.out, args.systemd, args.hardware)
