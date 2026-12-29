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
from serve.virtax import Virtax
from tools.prove import ensure, save
from tools.walkthrough import CLI, port_pair


async def test_restart(out):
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
    owners = data / "workers"
    auth = None
    prefix = ""

    async def cli(op, *values, expected=0):
        p = await asyncio.create_subprocess_exec(
            CLI, op, *values, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        out, _ = await asyncio.wait_for(p.communicate(), 180)
        ensure(p.returncode == expected, f"Unexpected {op} exit {p.returncode}")
        return out.decode().strip()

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
                await cli("suspend", "--port", str(port))
                ensure(await proc.wait() == 0, "Suspend failed")
                await inventory(0, 3, 1)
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
    asyncio.run(test_restart(parser.parse_args().out.resolve()))
