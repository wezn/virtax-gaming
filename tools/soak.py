"""Repeat whole playtests through the real service. Verify every round leaves just the source."""

import argparse
import asyncio
import contextlib
import secrets
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

from serve.game import ROOT, milliseconds
from serve.virtax import Virtax
from tools.prove import ensure, save
from tools.walkthrough import studio


async def exercise(cli, viewer, out, rounds, hardware):
    start = time.monotonic()
    url = urlsplit(await asyncio.to_thread(cli, "link"))
    host = url.fragment
    private = f"http://{url.netloc}/api/"
    public = f"http://127.0.0.1:{viewer}/api/"
    result = {"timestamp": datetime.now(UTC).isoformat(), "hardware": hardware, "completed": []}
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
                        msg.type == aiohttp.WSMsgType.BINARY and msg.data.startswith(b"\0\xff\xd8"),
                        "Unexpected viewer frame",
                    )
            raise RuntimeError("Viewer closed without revocation")

        async def dash(token, power):
            # Deliver an identical concurrent request twice and check the turn advanced once.
            key = secrets.token_hex(16)
            payload = {"op": "dash", "power": power}
            await asyncio.gather(*(call(token, "action", payload, key=key) for _ in range(2)))
            state = (await call(token))["room"]
            ensure(
                state["attempts"] == 1 and state["game"]["power"] == power, "Input duplicate or cross-talk"
            )
            return state["game"]["sha"]

        for cycle in range(1, rounds + 1):
            t = time.monotonic()
            await act(host, "share", prompt=f"Check round {cycle}")
            room = (await call(host))["room"]
            ensure(room["start"]["sha"] == begin and room["joined"] == 0, "Source changed")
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
            entry = (await call(lobby["key"], "lobby/enter", {"id": listing["id"]}))["entry"]
            live = []
            queued = []
            participants = await asyncio.gather(*(join(entry) for _ in range(6)))
            await call(entry, "join", {}, expected=429)
            async with contextlib.AsyncExitStack() as group, asyncio.TaskGroup() as readers:
                tasks = []
                for ticket in participants:
                    ws = await group.enter_async_context(client.ws_connect(public + "live", heartbeat=18))
                    await ws.send_str(ticket)
                    state = (await ws.receive_json(timeout=8))["room"]
                    image = await ws.receive_bytes(timeout=8)
                    ensure(image.startswith(b"\0\xff\xd8"), "Missing initial frame")
                    (live if state["seat"] else queued).append(ticket)
                    tasks.append(readers.create_task(watch(ws)))
                ensure(len(live) == len(queued) == 3, "Admission split changed")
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
                await act(host, "back")
                await act(host, "end")
                async with asyncio.timeout(15):
                    await asyncio.gather(*tasks)
                ensure(all(task.result() > 0 for task in tasks), "Missing live updates")
            async with asyncio.timeout(10):
                while True:
                    health = await call(host, "ops")
                    if not health["sockets"]:
                        break
                    await asyncio.sleep(0.05)
            ensure(
                health["ready"]
                and not health["receipts"]
                and not health["pending_returns"]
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
                "ms": milliseconds(t),
                "warm_ms": room["warm_ms"],
                "report_to_refill_ms": change,
                "studio_rss_bytes": health["studio_resident_bytes"],
                "open_files": health["studio_open_files"],
            }
            result["completed"].append(info)
            print(
                f"Round {cycle} verified in {info['ms']} ms. Three clean promotions, six revoked sockets.",
                flush=True,
            )
            save(out / "soak.json", result)
        result.update(
            verified_viewers=rounds * 6,
            verified_handbacks=rounds * 3,
            clean_rounds=rounds,
            elapsed_ms=milliseconds(start),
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
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument("--out", type=Path, default=ROOT / ".build/soak")
    args = parser.parse_args()
    if not 1 <= args.rounds <= 32:
        parser.error("Choose 1-32 rounds")
    args.out.mkdir(parents=True, exist_ok=True)
    options = ("--seats", "3", "--queue", "3") + (("--recover",) if args.hardware else ())
    with studio(args.out / "studio.log", not args.hardware, fast=True, options=options) as (cli, viewer):
        result, prefix = asyncio.run(exercise(cli, viewer, args.out, args.rounds, args.hardware))
    if args.hardware:
        result["remaining"] = asyncio.run(remaining(prefix))
        ensure(not any(result["remaining"].values()), "Worker resources left after shutdown")
    result["clean_shutdown"] = True
    save(args.out / "soak.json", result)
    print("Reconciliation and shutdown verified.", flush=True)


if __name__ == "__main__":
    main()
