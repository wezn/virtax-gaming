"""Test an isolated studio at its supported room limit on loopback."""

import argparse
import asyncio
import json
import logging
import secrets
import tempfile
import time
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import aiohttp
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from serve import results as saved_results
from serve.admission import Limits
from serve.game import milliseconds
from serve.http import Gateway
from serve.preview import Preview
from serve.room import MAX_REPORTS, Studio
from serve.virtax import Virtax
from tools.prove import ensure, save


async def exercise(engine, out):
    limits = Limits(seats=8, queue=64)
    total = limits.seats + limits.queue
    results = {"timestamp": datetime.now(UTC).isoformat(), "engine": engine.label}
    drift = []
    done = asyncio.Event()

    async def watch():
        while not done.is_set():
            t = time.monotonic()
            await asyncio.sleep(0.1)
            drift.append(max(0, milliseconds(t) - 100))

    async with AsyncExitStack() as stack:
        local = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=out)))
        stack.enter_context(patch.object(saved_results, "FOLDER", local / "results"))
        await stack.enter_async_context(engine)
        studio = Studio(engine, limits=limits)
        await studio.boot()
        await studio.share("Can you get through the pink gate?")
        room = studio.room
        results["capture_ms"] = room.point.capture_ms
        results["warm_ms"] = room.elapsed_ms
        print(f"{limits.seats} verified seats in {room.elapsed_ms / 1000:.2f}s after capture.", flush=True)

        async def site(viewer):
            gate = Gateway(studio, origins=set(), viewer_only=viewer)
            server = await stack.enter_async_context(TestServer(gate.app, host="127.0.0.1"))
            origin = str(server.make_url("/")).rstrip("/")
            gate.origins.add(origin)
            return origin

        public = await site(True)
        private = await site(False)
        pw = await stack.enter_async_context(async_playwright())
        browser = await pw.chromium.launch()
        stack.push_async_callback(browser.close)
        wall = await browser.new_page(viewport={"width": 1920, "height": 1080})
        admin = await browser.new_page(viewport={"width": 1280, "height": 900})
        await asyncio.gather(
            wall.goto(private + "/wall#" + studio.wall_key),
            admin.goto(private + "/studio#" + studio.secret),
        )
        await expect(wall.locator(".tile")).to_have_count(limits.seats + 1)
        await expect(admin.locator(".seat")).to_have_count(limits.seats)
        await wall.evaluate("document.fonts.ready")
        ensure(
            await wall.evaluate("""() => [...document.querySelectorAll('.tile,.multiview footer,.multiview header')].every(n=>{
            const r=n.getBoundingClientRect()
            return r.width>500 && r.x>=0 && r.y>=0 && r.right<=innerWidth && r.bottom<=innerHeight
        })"""),
            "Clipped OBS grid",
        )
        client = await stack.enter_async_context(
            aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=160))
        )
        seats = {}
        queue = {}
        joined = []

        async def call(path, token, data=None, status=200):
            async with client.request(
                "GET" if data is None else "POST",
                public + "/api/" + path,
                headers={"Authorization": "Bearer " + token},
                json=data,
            ) as response:
                ensure(response.status == status, f"{path} failed with status {response.status}")
                return await response.json()

        async def spectators():
            await studio.command(studio.secret, {"op": "lobby", "action": "open"})
            await studio.command(
                studio.secret,
                {
                    "op": "lobby",
                    "action": "list",
                    "lobby": studio.lobby.id,
                    "room": room.access.id,
                    "invite": room.invite,
                },
            )
            headers = {"Authorization": "Bearer " + studio.lobby.token}
            listing = room.access.listing

            async def read(poster):
                path = "/api/lobby" + ("/poster/" + listing.id if poster else "")
                async with client.get(public + path, headers=headers) as response:
                    if response.status == 429:
                        ensure(int(response.headers["Retry-After"]) > 0, "Missing lobby retry delay")
                        await response.read()
                        return True
                    ensure(response.status == 200, "Unexpected lobby response")
                    if poster:
                        ensure(await response.read() == room.point.first.jpeg, "Incorrect lobby poster")
                    else:
                        view = await response.json()
                        ensure(view["room"]["id"] == listing.id, "Incorrect listing")
                        ensure(listing.token not in json.dumps(view), "Lobby leaked the entry key")
                    return False

            start = time.monotonic()
            polls = posters = 0
            for _ in range(10):
                sample = await asyncio.gather(*(read(i >= 60) for i in range(72)))
                polls += sum(sample[:60])
                posters += sum(sample[60:])
            ensure(polls and posters and not room.players, "Could not reproduce a spectator rush")
            results["lobby"] = {
                "polls": 600,
                "posters": 120,
                "limited_polls": polls,
                "limited_posters": posters,
                "elapsed_ms": milliseconds(start),
            }
            print(f"Lobby delayed {polls} polls and {posters} previews. No games reserved.", flush=True)

        async def arrive():
            start = time.monotonic()
            selection = {"id": room.access.listing.id}
            entry = await call("lobby/enter", studio.lobby.token, selection)
            token = (await call("join", entry["entry"], {}))["ticket"]
            ws = await stack.enter_async_context(
                client.ws_connect(public + "/api/live?frames=png", heartbeat=18)
            )
            await ws.send_str(token)
            state = await ws.receive_json(timeout=10)
            image = await ws.receive_bytes(timeout=10)
            ensure(image == b"\0" + room.point.first.lossless, "Unexpected opening frame")
            joined.append(milliseconds(start))
            r = state["room"]
            (seats if r["seat"] else queue)[r["seat"] or r["position"]] = token
            return ws

        async def drain(ws):
            async for msg in ws:
                if msg.type == aiohttp.WSMsgType.TEXT and msg.json().get("ended"):
                    return True
            return False

        async def play(token, power):
            t = time.monotonic()
            await call("action", token, {"op": "dash", "power": power})
            state = (await call("state", token))["room"]
            ensure(state["game"]["power"] == power and state["attempts"] == 1, "Inputs crossed seats")
            return milliseconds(t)

        async def report(token):
            async with client.post(
                public + "/api/action",
                headers={"Authorization": "Bearer " + token},
                json={"op": "report", "note": "Private test report"},
            ) as response:
                ensure(response.status in (200, 409), f"Submission failed with {response.status}")
                return response.status

        async def save_batch():
            expected = list(reversed(room.reports))
            body = {"op": "collect-results", "room": room.access.id, "reports": expected}
            headers = {
                "Authorization": "Bearer " + studio.secret,
                "Idempotency-Key": secrets.token_hex(16),
            }

            async def send():
                async with client.post(private + "/api/action", headers=headers, json=body) as response:
                    ensure(response.status == 200, f"Collection failed with {response.status}")
                    return await response.json()

            left, right = await asyncio.gather(send(), send())
            ensure(
                left == right and left["cleared"] == len(expected), "Collection duplicated or incomplete"
            )
            record = await asyncio.to_thread(saved_results.read, left["id"])
            rows = record["data"]["reports"]
            ensure([r["id"] for r in reversed(rows)] == expected, "An unexpected report was saved")
            ensure(not room.reports and not engine.retired.pending, "Incomplete checkpoint cleanup")
            ensure("Private test report" not in json.dumps(studio.wall()[0]), "Leaked a private note")
            return {r["fixture"]["observed"]["power"] for r in rows}

        async with asyncio.TaskGroup() as group:
            monitor = group.create_task(watch())
            try:
                await spectators()
                clients = await asyncio.gather(*(arrive() for _ in range(total)))
                readers = [group.create_task(drain(ws)) for ws in clients]
                ensure(set(seats) == set(range(1, limits.seats + 1)), "Seat missing")
                ensure(set(queue) == set(range(1, limits.queue + 1)), "Queue position missing")
                await call("join", room.invite, {}, 429)
                await call("lobby/enter", studio.lobby.token, {"id": room.access.listing.id}, 429)
                results["lobby"]["admitted"] = len(clients)
                results.update(
                    active=len(seats), waiting=len(queue), join_ms=sorted(joined), excess_status=429
                )
                print(f"{total} sockets joined. Slowest initial frame {max(joined)} ms.", flush=True)
                results["move_ms"] = await asyncio.gather(
                    *(play(token, 50 + n * 5) for n, token in sorted(seats.items()))
                )
                await expect(wall.locator(".tile.available")).to_have_count(0)
                await wall.wait_for_function(
                    "() => [...document.querySelectorAll('.tile canvas')].every(n => n.dataset.painted && n.width===1280)"
                )
                await wall.screenshot(path=out / "wall.png")
                await admin.screenshot(path=out / "studio.png")
                submitted = time.monotonic()
                statuses = await asyncio.gather(*(report(t) for t in seats.values()))
                refused = [t for t, code in zip(seats.values(), statuses, strict=True) if code == 409]
                ensure(
                    statuses.count(200) == len(room.reports) == MAX_REPORTS
                    and len(refused) == limits.seats - MAX_REPORTS,
                    "Report capacity changed under concurrent submission",
                )
                first = await save_batch()
                ensure(
                    all(code == 200 for code in await asyncio.gather(*(report(t) for t in refused))),
                    "A player could not submit after the first batch",
                )
                second = await save_batch()
                ensure(
                    first.isdisjoint(second)
                    and first | second == {50 + n * 5 for n in seats}
                    and len(saved_results.catalogue()["sets"]) == 2,
                    "Concurrent return lost or duplicated",
                )
                results.update(
                    batch_sizes=[len(first), len(second)],
                    retried=len(refused),
                    capture_and_save_ms=milliseconds(submitted),
                )
                print("Eight reports saved in two batches. Both blocked submissions retried.", flush=True)
                t = time.monotonic()
                await asyncio.gather(*(call("action", token, {"op": "leave"}) for token in seats.values()))
                results["turnover_ms"] = milliseconds(t)
                promoted = [queue[i] for i in range(1, limits.seats + 1)]
                state = await asyncio.gather(*(call("state", token) for token in promoted))
                ensure({s["room"]["seat"] for s in state} == set(seats), "Out of order promotion")
                ensure(
                    all(s["room"]["game"]["sha"] == room.point.first.sha for s in state),
                    "Contaminated start",
                )
                await studio.end()
                async with asyncio.timeout(12):
                    ensure(all(await asyncio.gather(*readers)), "Revocation failed")
                results.update(promoted=len(promoted), revoked=total)
            finally:
                done.set()
                await monitor
        results["max_event_loop_delay_ms"] = max(drift)
        ensure(not room.players and len(engine.machines) == 1, "Leaked live room")
    save(out / "load.json", results)
    print(
        "Turns isolated. Fresh promotions and revocations verified. Longest loop delay", max(drift), "ms."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument("--out", type=Path, default=Path(".build/load"))
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(exercise(Virtax() if args.hardware else Preview(fast=True), args.out))
