"""Hardware-only acceptance exercise. Does not contact a live studio or use its credentials."""

import asyncio
import hashlib
import json
import time
from datetime import UTC, datetime

from serve import cases
from serve.game import Frame, match, milliseconds
from serve.room import Studio, point_info
from serve.virtax import Virtax


def ensure(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def save(path, obj):
    path.write_text(json.dumps(obj, indent=2) + "\n")


async def prove(args):
    out = args.out
    out.mkdir(parents=True, exist_ok=True)

    def image(name, frame: Frame):
        (out / f"{name}.jpg").write_bytes(frame.jpeg)
        return frame.sha

    t = time.monotonic()
    proof = {"timestamp": datetime.now(UTC).isoformat(), "game_sha256": cases.fingerprint("quay")}
    async with Virtax() as e:
        prefix = e.prefix
        studio = Studio(e)

        async def host(op, **other):
            await studio.command(studio.secret, {"op": op, **other})

        await studio.boot()
        source = studio.source
        info = json.loads(await e.renderer(source.name, b"I"))
        ensure("NVIDIA" in info["renderer"] and info["checkpointable"], "Hardware graphics required")
        proof.update(
            renderer=source.state["renderer"],
            driver=info["version"],
            device=info["display"],
            boot_ms=source.ready_ms,
            source=image("source", source.frame),
        )
        await host("share")
        room = studio.room
        proof.update(start=point_info(room.point), prepare_ms=room.elapsed_ms)
        people = [room.admit(room.invite, None) for _ in range(4)]
        ensure([p.seat for p in people] == [1, 2, 3, 0], "Seat allocation")
        proof["players"] = [
            {
                "slot": seat.number,
                "restore_ms": seat.game.ready_ms,
                "initial": seat.game.frame.sha,
                "gpu": seat.game.state["field"],
            }
            for seat in room.seats
        ]
        for seat in room.seats:
            match(source.state, seat.game.state)
            ensure(source.frame.sha == seat.game.frame.sha, "First image changed")
        print("Three verified private copies. A fourth player is waiting.")
        await asyncio.gather(
            *(
                studio.command(p.ticket, {"op": "dash", "power": power})
                for p, power in zip(people[:3], (55, 85, 95), strict=True)
            )
        )
        for seat, row in zip(room.seats, proof["players"], strict=True):
            row.update(cases.summary(seat.game), **seat.game.timings)
            image(f"seat-{seat.number}", seat.game.frame)
        ensure(
            len({s.game.state["field"] for s in room.seats}) == 3, "Three distinct continuations required"
        )
        ensure(
            [s.game.state["outcome"] for s in room.seats] == ["blocked", "escaped", "blocked"],
            "Wrong play outcome",
        )
        await source.act("status")
        match(room.point.state, source.state)
        ensure(room.point.first.sha == source.frame.sha, "Source changed after viewer actions")
        proof["source_unchanged"] = True
        print("Independent dashes returned blocked / escaped / blocked. Source intact.")
        await studio.command(
            people[1].ticket, {"op": "report", "note": "The 85% dash slips through the gate."}
        )
        report = room.reports[people[1].reported]
        await host("take", id=report.id)
        review = studio.inspection
        proof.update(handoff=point_info(report.point), handoff_ms=review.ready_ms)
        ensure(review.frame.sha == room.seats[1].game.frame.sha, "Returned session changed")
        await host("jump")
        ensure(review.state["field"] != report.point.state["field"], "Takeover did not advance")
        await room.seats[1].game.act("status")
        match(report.point.state, room.seats[1].game.state)
        proof["takeover"] = {
            "frame": image("takeover", review.frame),
            "field": review.state["field"],
            "tick": review.state["tick"],
        }
        await host("test", id=report.id)
        a, b = report.results["original"], report.results["patched"]
        ensure(not a["passed"] and b["passed"] and b["blocked"] == b["tested"] == 19, "Regression failed")
        proof.update(regression=report.results)
        save(out / "gate.json", cases.export(room.point, report.point))
        for name, frame in report.screens.items():
            image(name, frame)
        print("Handback advanced in isolation. Original fails. Patched gate blocks all 19 inputs.")
        await studio.command(people[0].ticket, {"op": "leave"})
        ensure(
            people[3].seat == 1 and room.seats[0].game.frame.sha == room.point.first.sha,
            "Queue leaked prior state",
        )
        proof["queue_promoted"] = True
        control = await e.restore(room.point)
        await control.act("reset-field")
        before = control.state["field"]
        await control.act("dash", 85)
        ensure(
            control.state["outcome"] == "blocked" and before != room.point.state["field"],
            "Field has no effect",
        )
        proof["cleared_field"] = {"before": before, "after": cases.summary(control)}
        image("without-tide", control.frame)
        await control.close()
        await host("end")
        await source.act("status")
        match(studio.begin.state, source.state)
        print("Clearing only the GPU tide changes the same input to blocked.")
    check = Virtax()
    await check.connect()
    try:
        inventory = await check.api()
        proof["remaining"] = {
            kind: sum(x["name"].startswith(prefix) for x in inventory[kind])
            for kind in ("networks", "disks", "machines", "points")
        }
        ensure(not any(proof["remaining"].values()), "Disposable resources still registered")
    finally:
        await check.client.close()
    proof["elapsed_ms"] = milliseconds(t)
    save(out / "proof.json", proof)
    files = sorted([*out.glob("*.jpg"), out / "gate.json", out / "proof.json"])
    (out / "SHA256SUMS").write_text(
        "".join(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n" for f in files)
    )
    print("Verified cleanup. Evidence written to", out.resolve())
