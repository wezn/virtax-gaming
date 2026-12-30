"""Fill a disposable room on loopback, turn over all seats twice and verify the return limit."""

import argparse
import asyncio
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

from serve.game import ROOT
from tools.prove import ensure, save
from tools.walkthrough import studio


async def exercise(cli, viewer, preview):
    owner = urlsplit(await asyncio.to_thread(cli, "link"))
    private = f"http://{owner.netloc}"
    public = f"http://127.0.0.1:{viewer}"
    report = {"timestamp": datetime.now(UTC).isoformat()}

    async with AsyncExitStack() as stack:
        client = await stack.enter_async_context(aiohttp.ClientSession())

        async def call(token, path, data=None, code=200):
            origin = private if token == owner.fragment else public
            async with client.request(
                "GET" if data is None else "POST",
                f"{origin}/api/{path}",
                headers={"Authorization": "Bearer " + token},
                json=data,
                allow_redirects=False,
            ) as r:
                ensure(r.status == code, f"{path}: expected {code}, got {r.status}")
                return await r.json()

        async def act(token, op, *, code=200, **kwargs):
            return await call(token, "action", {"op": op, **kwargs}, code)

        async with asyncio.timeout(120):
            while True:
                state = await call(owner.fragment, "state")
                if state["stage"] == "ready":
                    break
                ensure(state["stage"] != "error", "Studio startup failed")
                await asyncio.sleep(0.25)
        ensure(state["hardware"] != preview, "Wrong backend")
        start = state["source"]["sha"]
        report.update(engine=state["engine"], renderer=state["source"]["renderer"], initial=start)
        link = urlsplit(await asyncio.to_thread(cli, "share"))
        ensure(link.port == viewer, "Invitation must use the viewer listener")

        async def join():
            return (await call(link.fragment, "join", {}))["ticket"]

        tickets = await asyncio.gather(*(join() for _ in range(15)))
        ensure(len(set(tickets)) == 15, "Duplicate seat ticket")
        await call(link.fragment, "join", {}, 429)

        async def open_view(ticket):
            ws = await stack.enter_async_context(
                client.ws_connect(public + "/api/live?frames=png", heartbeat=18)
            )
            await ws.send_str(ticket)
            data = await ws.receive_json(timeout=12)
            frame = await ws.receive_bytes(timeout=12)
            ensure(frame.startswith(b"\0\x89PNG\r\n\x1a\n"), "Wrong channel or missing PNG")
            return data["room"], frame, ws

        async def drain(ws):
            async for msg in ws:
                if msg.type == aiohttp.WSMsgType.TEXT and msg.json().get("ended"):
                    return True
            return False

        views = await asyncio.gather(*(open_view(t) for t in tickets))
        ensure(len({frame for _, frame, _ in views}) == 1, "Different starting images")
        active, waiting = {}, {}
        for token, (r, _, _) in zip(tickets, views, strict=True):
            if r["seat"]:
                active[r["seat"]] = token
            else:
                waiting[r["position"]] = token
        ensure(set(active) == {1, 2, 3} and set(waiting) == set(range(1, 13)), "Unexpected queue")
        report.update(active=len(active), waiting=len(waiting), extra_join_status=429, rounds=[])
        print("Three seats and twelve queued clients have the same initial image.", flush=True)

        async with asyncio.TaskGroup() as group:
            readers = [group.create_task(drain(ws)) for _, _, ws in views]
            players = [active[n] for n in (1, 2, 3)]
            for turn in range(2):
                powers = (55, 85, 95)
                await asyncio.gather(
                    *(act(t, "dash", power=p) for t, p in zip(players, powers, strict=True))
                )
                after = await asyncio.gather(*(call(t, "state") for t in players))
                games = [s["room"]["game"] for s in after]
                outcomes = [g["outcome"] for g in games]
                ensure(outcomes == ["blocked", "escaped", "blocked"], "Outcomes drifted")
                notes = [f"Batch {turn + 1}, player {i + 1}" for i in range(3)]
                await asyncio.gather(
                    *(act(t, "report", note=n) for t, n in zip(players, notes, strict=True))
                )
                current = await call(owner.fragment, "state")
                ensure(current["source"]["sha"] == start, "Source changed")
                returns = current["room"]["reports"]
                ensure(len(returns) == 3 * (turn + 1), "Concurrent report lost")
                by_note = {item["note"]: item["handoff"]["sha"] for item in returns}
                for note, game in zip(notes, games, strict=True):
                    ensure(by_note[note] == game["sha"], "Report linked to the wrong monitor")
                await asyncio.gather(*(act(t, "leave") for t in players))
                players = [waiting[n + turn * 3] for n in (1, 2, 3)]
                # A returned player may already be looking at a read-only
                # receipt. Leaving that page need not wait on VM replacement.
                async with asyncio.timeout(60):
                    while True:
                        current = await call(owner.fragment, "state")
                        if current["room"]["queued"] == 12 - 3 * (turn + 1):
                            break
                        await asyncio.sleep(0.1)
                states = await asyncio.gather(*(call(t, "state") for t in players))
                promoted = [s["room"] for s in states]
                ensure({s["seat"] for s in promoted} == {1, 2, 3}, "Wrong queue order")
                ensure(all(s["game"]["sha"] == start for s in promoted), "Stale seat state")
                report["rounds"].append(dict(outcomes=outcomes, fresh_starts=3, reports=len(returns)))
                print(f"Batch {turn + 1}: three matching returns and three clean promotions.", flush=True)

            await act(players[0], "dash", power=85)
            await act(players[0], "report", code=409)
            await act(owner.fragment, "dismiss", id=returns[-1]["id"])
            await act(players[0], "report", note="Seventh run")
            state = await call(owner.fragment, "state")
            final = state["room"]["reports"]
            ensure(len(final) == 6 and final[0]["note"] == "Seventh run", "Return slot not reused")
            ensure(state["source"]["sha"] == start, "Source moved during turnover")
            await act(owner.fragment, "end")
            async with asyncio.timeout(15):
                ensure(all(await asyncio.gather(*readers)), "Missing revocation")
            await call(link.fragment, "join", {}, 410)
            report.update(full_status=409, slot_reused=True, revoked=len(readers), closed_join_status=410)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / ".build/capacity")
    parser.add_argument("--hardware", action="store_true", help="Use a fresh Virtax GPU room")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    with studio(args.out / "studio.log", not args.hardware, fast=True) as (cli, viewer):
        report = asyncio.run(exercise(cli, viewer, not args.hardware))
    save(args.out / "capacity.json", report)
    print("Return slot reused. All viewers revoked and room removed.")
