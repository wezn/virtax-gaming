"""Repeat whole playtests through the real service. Verify every round leaves just the source."""

import argparse
import asyncio
import contextlib
import secrets
import shutil
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

from serve.game import ROOT, milliseconds
from serve.virtax import Virtax
from tools.prove import ensure, save
from tools.walkthrough import studio

PNG = b"\x89PNG\r\n\x1a\n"


class Broadcast:
    """A continuous read-only browser source across grid, takeover and idle views."""

    def __init__(self, initial):
        self.begin = initial["source"]["sha"]
        self.modes = asyncio.Queue(maxsize=8)
        self.frames = self.updates = self.returns = 0

    async def watch(self, ws):
        mode = None
        async for msg in ws:
            ensure(msg.type == aiohttp.WSMsgType.TEXT, "Missing broadcast state")
            data = msg.json()
            ensure(
                data["role"] == "wall"
                and "wall_key" not in data
                and "lobby" not in data
                and "reports" not in msg.data
                and "Turn " not in msg.data,
                "Private player data reached the broadcast",
            )
            packets = {}
            for channel in data["updates"]:
                raw = await ws.receive_bytes(timeout=10)
                ensure(raw[0] == channel and raw.startswith(PNG, 1), "Wrong monitor on stream")
                packets[channel] = raw[1:]
                self.frames += 1
            self.updates += 1
            if data.get("review"):
                next_mode = "run"
                ensure(data["review"]["mode"] == "run", "Unexpected stream view")
                if mode != next_mode:
                    ensure(packets[4] == packets[8], "Takeover did not match the submitted monitor")
                    self.returns += 1
            else:
                ensure(data["source"]["sha"] == self.begin, "Changed broadcast source")
                next_mode = data["room"]["prompt"] if data["room"] else "idle"
            if mode != next_mode:
                self.modes.put_nowait(next_mode)
                mode = next_mode
        raise RuntimeError("The persistent broadcast disconnected")

    async def wait(self, mode):
        ensure(await asyncio.wait_for(self.modes.get(), 15) == mode, "Broadcast missed a transition")


async def exercise(cli, viewer, out, rounds, hardware, *, stream=False, think_seconds=0):
    start = time.monotonic()
    url = urlsplit(await asyncio.to_thread(cli, "link"))
    host = url.fragment
    private = f"http://{url.netloc}/api/"
    public = f"http://127.0.0.1:{viewer}/api/"
    result = {"timestamp": datetime.now(UTC).isoformat(), "hardware": hardware, "completed": []}
    collected = set()
    reports = 0
    async with contextlib.AsyncExitStack() as stack:
        client = await stack.enter_async_context(
            aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120))
        )
        if hardware:
            worker = Virtax()
            await worker.connect()
            stack.push_async_callback(worker.client.close)

        async def call(token, path="state", body=None, *, expected=200, key=None):
            headers = {"Authorization": "Bearer " + token}
            if key:
                headers["Idempotency-Key"] = key
            async with client.request(
                "GET" if body is None else "POST",
                (private if token == host else public) + path,
                headers=headers,
                json=body,
                allow_redirects=False,
            ) as response:
                ensure(
                    response.status == expected, f"{path} returned {response.status}, expected {expected}"
                )
                return await response.json()

        async def act(token, op, **fields):
            return await call(token, "action", {"op": op, **fields}, key=secrets.token_hex(16))

        async with asyncio.timeout(150):
            while True:
                status = await call(host, "ops")
                if status["ready"]:
                    break
                ensure(status["stage"] != "error", "Studio failed to start")
                await asyncio.sleep(0.1)
        initial = await call(host)
        ensure(bool(initial["hardware"]) == hardware, "Wrong backend")
        begin = initial["source"]["sha"]
        prefix = initial["source"]["name"].rsplit("-s", 1)[0]
        await act(host, "lobby", action="open")
        lobby = (await call(host))["lobby"]
        result["engine"] = initial["engine"]
        if stream:
            readers = await stack.enter_async_context(asyncio.TaskGroup())
            wall = await stack.enter_async_context(
                client.ws_connect(private + "wall?frames=png", heartbeat=18)
            )
            await wall.send_str(initial["wall_key"])
            broadcast = Broadcast(initial)
            watch_wall = readers.create_task(broadcast.watch(wall))
            stack.callback(watch_wall.cancel)
            await broadcast.wait("idle")
            result["think_seconds"] = think_seconds

        async def join(entry):
            return (await call(entry, "join", {}))["ticket"]

        async def watch(ws):
            count = 0
            async for msg in ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    data = msg.json()
                    if data.get("ended"):
                        return count
                    ensure(
                        data["role"] == "player" and "wall_key" not in data and "lobby" not in data,
                        "Player received private state",
                    )
                    count += 1
                else:
                    ensure(
                        msg.type == aiohttp.WSMsgType.BINARY and msg.data.startswith(b"\0" + PNG),
                        "Unexpected viewer frame",
                    )
            raise RuntimeError("Viewer closed without revocation")

        async def dash(token, power):
            # Deliver an identical concurrent request twice and check the turn advanced once.
            key = secrets.token_hex(16)
            payload = {"op": "dash", "power": power, "version": 0}
            await asyncio.gather(*(call(token, "action", payload, key=key) for _ in range(2)))
            state = (await call(token))["room"]
            ensure(
                state["attempts"] == 1 and state["game"]["power"] == power, "Input duplicate or cross-talk"
            )
            return state["game"]["sha"]

        async def verify_batch(cycle, count):
            catalogue = await call(host, "results")
            keys = {item["id"] for item in catalogue["sets"]}
            ensure(len(keys) == cycle and collected < keys, "Missing, duplicate or overwritten batch")
            (key,) = keys - collected
            record = await call(host, f"results/{key}")
            ensure(
                record["prompt"] == f"Check round {cycle}"
                and record["reports"] == count
                and record["tests"] == count
                and record["joined"] == 6
                and sorted(row["note"] for row in record["items"]) == [f"Turn {n}" for n in range(count)],
                "Saved batch did not match the playtest",
            )
            collected.add(key)

        for cycle in range(1, rounds + 1):
            t = time.monotonic()
            publish = cycle % 2 == 0
            options = {"list_in": lobby["id"]} if publish else {}
            await act(host, "share", prompt=f"Check round {cycle}", **options)
            room = (await call(host))["room"]
            ensure(room["start"]["sha"] == begin and room["joined"] == 0, "Source changed")
            if stream:
                await broadcast.wait(f"Check round {cycle}")
                ensure(not room["collection"]["enabled"], "Previous room leaked a retention preference")
                await act(host, "auto-results", room=room["access"]["id"], enabled=True, revision=0)
            if not publish:
                ensure(not (await call(lobby["key"], "lobby"))["room"], "Unlisted game leaked")
                await act(
                    host,
                    "lobby",
                    action="list",
                    lobby=lobby["id"],
                    room=room["access"]["id"],
                    invite=room["invite"],
                )
            listing = (await call(lobby["key"], "lobby"))["room"]
            ensure(listing and listing["prompt"] == room["prompt"], "Missing or stale listing")
            entry = (await call(lobby["key"], "lobby/enter", {"id": listing["id"]}))["entry"]
            live = []
            queued = []
            participants = await asyncio.gather(*(join(entry) for _ in range(6)))
            await call(entry, "join", {}, expected=429)
            async with contextlib.AsyncExitStack() as group, asyncio.TaskGroup() as readers:
                tasks = []
                for ticket in participants:
                    ws = await group.enter_async_context(
                        client.ws_connect(public + "live?frames=png", heartbeat=18)
                    )
                    await ws.send_str(ticket)
                    state = (await ws.receive_json(timeout=8))["room"]
                    image = await ws.receive_bytes(timeout=8)
                    ensure(image.startswith(b"\0" + PNG), "Missing initial frame")
                    (live if state["seat"] else queued).append(ticket)
                    tasks.append(readers.create_task(watch(ws)))
                ensure(len(live) == len(queued) == 3, "Admission split changed")
                if think_seconds:
                    # Keep all six player sockets idle across heartbeats, like
                    # viewers watching the streamer explain the challenge.
                    await asyncio.sleep(think_seconds)
                    status = await call(host, "ops")
                    ensure(
                        status["sockets"] == 7 and status["waiting"] == status["playing"] == 3,
                        "Lost an idle player or broadcast socket",
                    )
                await act(host, "access", action="rotate", room=room["access"]["id"])
                await call(entry, "join", {}, expected=410)
                for token in participants:
                    ensure(
                        (await call(entry, "join", {"resume": token}))["ticket"] == token,
                        "Reconnect failed",
                    )
                before = await asyncio.gather(
                    *(dash(p, n) for p, n in zip(live, (55, 85, 90), strict=True))
                )
                t1 = time.monotonic()
                await asyncio.gather(*(act(p, "report", note=f"Turn {idx}") for idx, p in enumerate(live)))
                async with asyncio.timeout(60):
                    while True:
                        state = await call(host)
                        if state["room"]["queued"] == 0:
                            break
                        await asyncio.sleep(0.05)
                change = milliseconds(t1)
                ensure(state["room"]["joined"] == 6 and len(state["room"]["reports"]) == 3, "Lost returns")
                for ticket in queued:
                    view = (await call(ticket))["room"]
                    if stream:
                        ensure(
                            view["offered"] and "game" not in view, "A queued turn started without consent"
                        )
                        await act(ticket, "start-turn")
                        view = (await call(ticket))["room"]
                    ensure(
                        view["seat"] and view["game"]["sha"] == begin, "New player inherited old progress"
                    )
                await asyncio.gather(*(dash(p, n) for p, n in zip(queued, (65, 95, 100), strict=True)))
                for idx, ticket in enumerate(live):
                    state = (await call(ticket))["room"]
                    ensure(
                        state["reported"] and state["game"]["sha"] == before[idx],
                        "Receipt followed another player",
                    )
                report = (await call(host))["room"]["reports"][0]
                await act(host, "take", id=report["id"])
                ensure(
                    (await call(host))["inspection"]["sha"] == report["handoff"]["sha"], "Takeover drift"
                )
                count = 3
                if stream:
                    await act(host, "present", id=report["id"], view="run")
                    await broadcast.wait("run")
                    # Alternate a full inbox with a partial final batch. Review
                    # stays open through the last captures and must not be cleared.
                    count = 6 if cycle % 2 else 5
                    await asyncio.gather(
                        *(
                            act(ticket, "report", note=f"Turn {idx}")
                            for idx, ticket in enumerate(queued[: count - 3], start=3)
                        )
                    )
                    reviewing = await call(host)
                    ensure(
                        reviewing["focus"] == report["id"] and len(reviewing["room"]["reports"]) == count,
                        "Collection interrupted an open review",
                    )
                await act(host, "back")
                if stream:
                    await broadcast.wait(f"Check round {cycle}")
                if count == 6:
                    async with asyncio.timeout(30):
                        while True:
                            current = await call(host)
                            if not current["busy"] and current["room"]["collection"]["batches"]:
                                break
                            await asyncio.sleep(0.1)
                    ensure(not current["room"]["reports"], "Automatic collection left live returns")
                await act(host, "end")
                if stream:
                    await broadcast.wait("idle")
                    await verify_batch(cycle, count)
                reports += count
                async with asyncio.timeout(15):
                    await asyncio.gather(*tasks)
                ensure(all(task.result() > 0 for task in tasks), "Missing live updates")
            async with asyncio.timeout(10):
                while True:
                    health = await call(host, "ops")
                    if health["sockets"] == int(stream):
                        break
                    await asyncio.sleep(0.05)
            ensure(
                health["ready"]
                and health["stream_views"] == int(stream)
                and not health["receipts"]
                and not health["pending_returns"]
                and not health["awaiting_start"]
                and not health["cleanup_pending"]
                and health["guests"] == health["points"] == 1,
                "Unexpected process, socket, or checkpoint after closing the room",
            )
            if hardware:
                inv = await worker.api()
                for kind in ("networks", "machines", "disks", "points"):
                    ensure(
                        sum(r["name"].startswith(prefix) for r in inv[kind]) == 1,
                        f"Guest resources left in {kind}",
                    )
            info = {
                "round": cycle,
                "one_step_listing": publish,
                "ms": milliseconds(t),
                "warm_ms": room["warm_ms"],
                "report_to_refill_ms": change,
                "studio_rss_bytes": health["studio_resident_bytes"],
                "open_files": health["studio_open_files"],
                "handbacks": count,
            }
            result["completed"].append(info)
            print(
                f"Round {cycle} verified in {info['ms']} ms. Three clean promotions, six revoked sockets.",
                flush=True,
            )
            save(out / "soak.json", result)
        result.update(
            verified_viewers=rounds * 6,
            verified_handbacks=reports,
            clean_rounds=rounds,
            elapsed_ms=milliseconds(start),
        )
        if stream:
            ensure(broadcast.returns == rounds and not watch_wall.done(), "Interrupted broadcast")
            combined = await call(host, "results/" + ",".join(sorted(collected)))
            ensure(
                combined["tests"] == 6
                and combined["reports"] == reports
                and len(combined.get("batches", [combined])) == rounds,
                "Repeated moves did not produce the same six fixtures across all saved batches",
            )
            result.update(
                accepted_turn_offers=rounds * 3,
                verified_result_sets=len(collected),
                distinct_tests=combined["tests"],
                full_batches=(rounds + 1) // 2,
                final_batches=rounds // 2,
                broadcast_updates=broadcast.updates,
                broadcast_frames=broadcast.frames,
                matched_broadcasts=broadcast.returns,
            )
        await act(host, "lobby", action="close", lobby=lobby["id"])
        await call(lobby["key"], "lobby", expected=410)
    return result, prefix


async def remaining(prefix):
    worker = Virtax()
    await worker.connect()
    try:
        inventory = await worker.api()
        return {
            kind: sum(row["name"].startswith(prefix) for row in inventory[kind])
            for kind in ("networks", "machines", "disks", "points")
        }
    finally:
        await worker.client.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=6)
    parser.add_argument(
        "--think-seconds",
        type=int,
        default=0,
        help="Idle time for six live sockets in each stream round (0-180)",
    )
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument(
        "--stream", action="store_true", help="Also exercise timed queue offers and opt-in batch collection"
    )
    parser.add_argument("--out", type=Path, default=ROOT / ".build/soak")
    args = parser.parse_args()
    if not 1 <= args.rounds <= 64:
        parser.error("Choose 1-64 rounds")
    if not 0 <= args.think_seconds <= 180 or (args.think_seconds and not args.stream):
        parser.error("Use --stream with a think time between 0 and 180 seconds")
    args.out.mkdir(parents=True, exist_ok=True)
    options = ("--seats", "3", "--queue", "3") + (("--recover",) if args.hardware else ())
    if args.stream:
        options += ("--ready-seconds", "60")
    state = Path(tempfile.mkdtemp(prefix="disposable-", dir=args.out))
    with studio(
        args.out / "studio.log", not args.hardware, fast=True, options=options, state_dir=state
    ) as (cli, viewer):
        result, prefix = asyncio.run(
            exercise(
                cli,
                viewer,
                args.out,
                args.rounds,
                args.hardware,
                stream=args.stream,
                think_seconds=args.think_seconds,
            )
        )
    if args.hardware:
        result["remaining"] = asyncio.run(remaining(prefix))
        ensure(not any(result["remaining"].values()), "Worker resources left after shutdown")
    ensure(not list((state / "workers").glob("ptm-*")), "Worker lease not removed")
    shutil.rmtree(state)
    result["clean_shutdown"] = True
    save(args.out / "soak.json", result)
    print("Reconciliation and shutdown verified.", flush=True)


if __name__ == "__main__":
    main()
