"""Test an app crash and a planned suspension on our own disposable GPU studio."""

import argparse
import asyncio
import os
import shutil
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

from serve import recovery
from serve.game import ROOT
from serve.results import read_file
from serve.storage import directory, locked_dir
from serve.virtax import Virtax
from tools.prove import ensure, save
from tools.walkthrough import CLI, port_pair


async def test_restart(out, *, expiry=False):
    out.mkdir(parents=True, exist_ok=True)
    data = Path(tempfile.mkdtemp(prefix="state-", dir=out))
    env = dict(os.environ, PTM_STATE_DIR=str(data))
    results = {"timestamp": datetime.now(UTC).isoformat()}
    port, viewer = port_pair()
    local = f"http://127.0.0.1:{port}/api/"
    public = f"http://127.0.0.1:{viewer}/api/"
    args = [
        CLI,
        "run",
        "--recover",
        "--game",
        ROOT / ".build/startrail",
        "--port",
        str(port),
        "--viewer-port",
        str(viewer),
        "--seats",
        "2",
    ]
    private = data / f"studio-{port}.key"
    if expiry:
        args.extend(("--minutes", "1"))
    owners = data / "workers"
    auth = None
    prefix = ""

    async def cli(op, *values, expected=0):
        child = env
        if op == "recover-results":
            missing = str(data / "no-worker")
            child = dict(env, VIRTAX_HOME=missing, VIRTAX_MESA=missing)
        p = await asyncio.create_subprocess_exec(
            CLI, op, *values, env=child, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        out, _ = await asyncio.wait_for(p.communicate(), 180)
        ensure(p.returncode == expected, f"Unexpected {op} exit {p.returncode}")
        return out.decode().strip()

    async def extract(returned, title):
        journal = recovery.for_port(owners, port).path
        before = journal.read_bytes()
        output = await cli("recover-results", prefix)
        ensure(output.startswith("Saved results "), "Recovery failed to return a batch ID")
        key = output.split()[-1]
        path = data / "results" / f"{key}.json"
        saved = path.read_bytes()
        record = read_file(path)["data"]
        (row,) = record["reports"]
        ensure(
            record["title"] == title
            and record["controls"] == ["Left", "Up", "Right", "Down"]
            and all(row[field] == returned[field] for field in ("id", "note", "author"))
            and row["fixture"]["pixels"]["observed"] == returned["handoff"]["sha"],
            "Offline results do not match the submitted run",
        )
        ensure(await cli("recover-results", prefix) == output, "Repeated extraction changed batch ID")
        ensure(journal.read_bytes() == before and path.read_bytes() == saved, "Rewrote private files")
        ensure(not (data / "no-worker").exists(), "Extraction accessed worker storage")
        results["offline_results_verified"] = True
        return path

    async def call(path, token, content=None, *, guest=False, code=200):
        async with http.request(
            "GET" if content is None else "POST",
            (public if guest else local) + path,
            headers={"Authorization": "Bearer " + token},
            json=content,
        ) as r:
            ensure(r.status == code, f"{path} returned {r.status}, expected {code}")
            return await r.json()

    async def act(op, ticket=None, **kw):
        return await call("action", ticket or auth, {"op": op, **kw}, guest=bool(ticket))

    async def start(log):
        nonlocal proc, auth
        proc = await asyncio.create_subprocess_exec(*args, env=env, stdout=log, stderr=subprocess.STDOUT)
        begin = time.monotonic()
        async with asyncio.timeout(140):
            while True:
                ensure(proc.returncode is None, f"Studio failed. Inspect {out}/studio.log")
                if private.exists():
                    key = private.read_text()
                    if key and key != auth:
                        state = await call("state", key)
                        if state["stage"] == "ready":
                            auth = key
                            results.setdefault("startup_ms", []).append(
                                round((time.monotonic() - begin) * 1000)
                            )
                            return state
                await asyncio.sleep(0.1)

    async def inventory(machines, points, networks):
        v = Virtax()
        await v.connect()
        try:
            inv = await v.api()
            for name, count in (
                ("machines", machines),
                ("disks", machines),
                ("points", points),
                ("networks", networks),
            ):
                actual = sum(obj["name"].startswith(prefix) for obj in inv[name])
                ensure(actual == count, f"Expected {count} {name}, saw {actual}")
        finally:
            await v.client.close()

    async def submit(token, button):
        await act("move", token, button=button)
        await act("report", token, note=f"Test route {button}")

    async def expired(log):
        nonlocal prefix
        await act("share", prompt="One minute to try this board")
        await cli("auto-results", "on", "--port", str(port))
        invitation = (await call("state", auth))["room"]["invite"]
        ticket = (await call("join", invitation, {}, guest=True))["ticket"]
        await submit(ticket, 2)
        room = (await call("state", auth))["room"]
        returned = room["reports"][0]
        await act("take", id=returned["id"])
        await act("test", id=returned["id"])
        await act("back")
        original = auth
        prefix = recovery.for_port(owners, port).prefix
        store = directory(data / "results")
        with locked_dir(store):
            print("Holding results storage through natural expiry and a crash.", flush=True)
            async with asyncio.timeout(100):
                while True:
                    room = (await call("state", auth))["room"]
                    if room["collection"]["holding"] and not room["seats"]:
                        break
                    await asyncio.sleep(0.5)
            ensure(recovery.for_port(owners, port).final, "Missing terminal recovery record")
            ensure(not list(store.glob("*.json")), "Saved through a locked directory")
            await inventory(1, 3, 1)
            proc.kill()
            await proc.wait()
            await cli("clean")
            await inventory(0, 3, 1)
            ensure("awaiting final save" in await cli("recoveries"), "Expiry not visible in CLI")
            state = await start(log)
            current = state["room"]
            ensure(
                current["recovered"]
                and not current["active"]
                and not current["seats"]
                and current["collection"]["holding"]
                and not current.get("invite"),
                "Restart created a playable room",
            )
            ensure(current["reports"][0]["id"] == returned["id"], "Lost held report")
            await inventory(1, 3, 1)
            await call("state", original, code=401)
            await call("state", ticket, guest=True, code=401)
            await call("join", invitation, {}, guest=True, code=410)
            await call("action", auth, {"op": "share"}, code=409)
            await cli("stop", "--port", str(port), expected=2)
            ensure(proc.returncode is None and not list(store.glob("*.json")), "Discarded held reports")
            print("No seats allocated on recovery. Testing a second protected shutdown.", flush=True)
            await cli("suspend", "--port", str(port))
            ensure(await proc.wait() == 0 and recovery.for_port(owners, port).final, "Suspension failed")
            await inventory(0, 3, 1)
        extracted = await extract(returned, "Startrail")
        saved = extracted.read_bytes()
        await start(log)
        async with asyncio.timeout(55):
            while (await call("state", auth))["room"]:  # noqa: ASYNC110 - another process
                await asyncio.sleep(0.2)
        (record,) = store.glob("*.json")
        ensure(record == extracted and record.read_bytes() == saved, "Rewrote the recovered batch")
        (row,) = read_file(record)["data"]["reports"]
        ensure(
            row["note"] == "Test route 2"
            and row["verification"] == "reproduced"
            and row["fixture"]["pixels"]["observed"] == returned["handoff"]["sha"],
            "Final save did not match the original submission",
        )
        ensure(not await cli("recoveries"), "Stale terminal record")
        await cli("stop", "--port", str(port))
        ensure(await proc.wait() == 0, "Shutdown failed")
        await inventory(0, 0, 0)
        results.update(
            hardware=True,
            expired=True,
            recovered_after_crash=True,
            protected_suspend=True,
            recovered_seats=0,
            stale_credentials_rejected=True,
            blocked_stop=True,
            verified_final_batches=1,
            verified_return=True,
            remaining_resources=0,
        )
        save(out / "final-save.json", results)
        print("Recovered the original note, return frame and verdict in one batch.", flush=True)

    async def recover_session(log, old):
        state = await start(log)
        ensure(state["selected"] == staged_id, "Recovery did not select the staged game")
        room = state["room"]
        ensure(
            room["active"] and room["access"]["private"] and room["access"]["paused"],
            "Reopened to visitors",
        )
        ensure(room["recovered"] and not room["invite"] and not room["waiting"], "Stale session")
        ensure(room["collection"]["enabled"] == old["collection"]["enabled"], "Batch setting changed")
        ensure(state["source"]["sha"] == old["start"]["sha"], "Shared point drift")
        ensure(
            all(s["game"]["sha"] == old["start"]["sha"] and not s["name"] for s in room["seats"]),
            "Copy drift",
        )

        def summary(r):
            return {
                x["id"]: (x["author"], x["note"], x["route"], x["handoff"]["sha"]) for x in r["reports"]
            }

        ensure(summary(old) == summary(room), "Lost or altered handback")
        return room

    proc = None
    with (out / "studio.log").open("w") as log:
        async with aiohttp.ClientSession() as http:
            try:
                opening = await start(log)
                if expiry:
                    return await expired(log)
                candidate = data / "developer-build"
                shutil.copytree(ROOT / ".build/startrail", candidate)
                manifest = candidate / "moment.json"
                manifest.write_text(manifest.read_text().replace("Startrail", "Startrail Recovery"))
                staged_id = (await cli("stage-game", str(candidate), "--port", str(port))).split()[-1]
                shutil.rmtree(candidate)
                await cli("switch-game", staged_id, "--port", str(port))
                await cli("unstage-game", staged_id, "--port", str(port), expected=2)
                await act("move", button=1)
                await act("share", prompt="Finish this route")
                await cli("auto-results", "on", "--port", str(port))
                state = await call("state", auth)
                ensure(state["room"]["collection"]["enabled"], "Batch setting did not apply")
                old_owner, old_wall = auth, state["wall_key"]
                invitation = state["room"]["invite"]
                players = [(await call("join", invitation, {}, guest=True))["ticket"] for _ in range(3)]
                ensure((await call("state", auth))["room"]["queued"] == 1, "Missing waiting player")
                await asyncio.gather(submit(players[0], 2), submit(players[1], 3))
                before = (await call("state", auth))["room"]
                ensure(len(before["reports"]) == 2 and before["joined"] == 3, "Setup incomplete")
                async with asyncio.timeout(30):
                    while before["queued"] or any(seat["op"] for seat in before["seats"]):
                        await asyncio.sleep(0.1)
                        before = (await call("state", auth))["room"]
                marker = recovery.for_port(owners, port)
                prefix = marker.prefix
                results["returns_before_crash"] = len(before["reports"])
                ensure(
                    all(
                        value not in marker.path.read_text()
                        for value in [*players, invitation, old_wall, old_owner]
                    ),
                    "Stored a credential",
                )
                await cli("clean")
                await inventory(3, 4, 1)
                print("Verified two pending returns. Killing only this test studio.", flush=True)
                proc.kill()
                await proc.wait()
                await cli("clean")
                await inventory(0, 4, 1)
                await cli("run", "--port", str(port), expected=2)
                await cli("run", "--recover", "--port", str(port), expected=2)
                await cli("unstage-game", staged_id, "--offline", "--port", str(port), expected=2)
                ensure(staged_id in await cli("staged", "--port", str(port)), "Protected build removed")
                ensure(prefix in await cli("recoveries"), "Wrong build destroyed recovery")
                recovered = await recover_session(log, before)
                ensure(
                    auth != old_owner and (await call("state", auth))["wall_key"] != old_wall,
                    "Reused credentials",
                )
                await call("state", old_owner, code=401)
                await call("state", players[0], guest=True, code=401)
                await call("join", invitation, {}, guest=True, code=410)
                await cli("discard-session", prefix, expected=2)
                print("Credentials rotated. Original start and both returns recovered.", flush=True)
                for r in recovered["reports"]:
                    await act("take", id=r["id"])
                    actual = (await call("state", auth))["inspection"]["sha"]
                    ensure(actual == r["handoff"]["sha"], "Takeover does not match")
                    await act("back")
                await act("dismiss", id=recovered["reports"][0]["id"])
                before = (await call("state", auth))["room"]
                await cli("recover-results", prefix, expected=2)
                await cli("suspend", "--port", str(port))
                ensure(await proc.wait() == 0, "Suspend failed")
                await inventory(0, 3, 1)
                extracted = await extract(before["reports"][0], "Startrail Recovery")
                await cli("forget-results", extracted.stem)
                restored = await recover_session(log, before)
                ensure(len(restored["reports"]) == 1, "Dismissed return reappeared")
                await act("access", action="resume", room=restored["access"]["id"])
                key = urlsplit(await cli("pass", "--port", str(port))).fragment
                p = await call("join", key, {}, guest=True)
                ensure(p["name"] == "Sol", "Reused prior player identity")
                batch = await act(
                    "collect-results", room=restored["access"]["id"], reports=[restored["reports"][0]["id"]]
                )
                ensure(
                    batch["cleared"] == 1
                    and batch["id"] in await cli("results")
                    and not recovery.for_port(owners, port).meta["reports"],
                    "Batch was not committed before releasing the returned point",
                )
                await submit(p["ticket"], 4)
                later = (await call("state", auth))["room"]
                ensure(
                    len(later["reports"]) == 1 and later["reports"][0]["author"] == "Sol",
                    "New batch did not accept another player",
                )
                proc.kill()
                await proc.wait()
                await cli("clean")
                await inventory(0, 3, 1)
                await recover_session(log, later)
                ensure(batch["id"] in await cli("results"), "Crash lost the saved batch")
                await cli("forget-results", batch["id"])
                saved_id = (await cli("save-end", "--port", str(port))).split()[-1]
                listing = await cli("results")
                ensure(listing.split()[0] == saved_id, "Final results were not listed")
                (report,) = read_file(data / "results" / f"{saved_id}.json")["data"]["reports"]
                ensure(
                    report["id"] == later["reports"][0]["id"] and report["note"] == "Test route 4",
                    "Final results do not match the recovered return",
                )
                await cli("forget-results", saved_id)
                ensure(not marker.path.exists(), "Ended room still protected")
                await cli("switch-game", opening["selected"], "--port", str(port))
                await cli("unstage-game", staged_id, "--port", str(port))
                ensure(not await cli("staged", "--port", str(port)), "Staged build was retained")
                await cli("stop", "--port", str(port))
                ensure(await proc.wait() == 0, "Studio teardown failed")
                await inventory(0, 0, 0)
                results.update(
                    verified_returns=2,
                    rotated=True,
                    suspended=True,
                    after_dismissal=1,
                    batch_survived_restart=True,
                    next_return_recovered=True,
                    auto_collection_preserved=True,
                    final_batch_verified=True,
                    staged_build_recovered=True,
                    protected_removal_blocked=True,
                    source_folder_removed=True,
                    remaining_resources=0,
                )
                save(out / "recovery.json", results)
                print("Suspension, dismissal, saved batch, new return, second crash and cleanup verified.")
            finally:
                if proc and proc.returncode is None:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), 180)
                await cli("clean")
                for item in recovery.available(owners):
                    # Only this test's isolated, newly created state directory.
                    await cli("discard-session", item.prefix)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path(".build/restart"))
    parser.add_argument("--expiry", action="store_true", help="Crash during a blocked final save")
    options = parser.parse_args()
    asyncio.run(test_restart(options.out.resolve(), expiry=options.expiry))
