"""Play Vector Range as Alice, Bob and Carol, then compare its starting disks.

These are fresh boots from private copy-on-write disks, never VM forks. Venus
cannot save a running Vulkan guest. All shared starts are temporary.
"""

import argparse
import asyncio
import json
import os
import random
import re
import secrets
import statistics
import struct
import tempfile
import time
from contextlib import closing
from pathlib import Path

from tools import slipstream, venus
from tools.launcher import community, range_shared
from tools.launcher.range_shared import RangeStore
from tools.launcher.shader_bench import discard, footprint, turn
from tools.launcher.vm_community_test import expect
from tools.launcher.windows_vm import WindowsMachine

READ = """cd /opt/venus/game
grep -E '^(Found effect|Pace) ' aim.log || true
grep -o 'Shader cache hit: [vf]s[.]' aim.log | sort | uniq -c"""
# Each finished frame names the last control event it includes.
CONTROLLED = """for i in $(seq 1 400); do
    for n in $(od -An -tu4 -j4 -N16 /dev/shm/virtax-range.bgra); do test "$n" = 0 || exit 0; done
    sleep .005
done
exit 1"""
MARK = """printf %s "$1" > /opt/venus/private-marker; sync; cat /opt/venus/private-marker"""
SEARCH = "test ! -e /opt/venus/private-marker && echo clean"


class Aim:
    """The game's own target sequence, so that every scripted player hits alike."""

    def __init__(self):
        self.seed, self.at, self.target = 177, [0, 0], [0.0, 0.0]

    def offset(self):
        self.seed = (self.seed * 1664525 + 1013904223) & 0xFFFFFFFF
        return ((self.seed >> 16) - 32768) / 32768

    def step(self):
        move = [round(t - a) for t, a in zip(self.target, self.at, strict=True)]
        self.at = [a + m for a, m in zip(self.at, move, strict=True)]
        self.target = [self.at[0] + self.offset() * 640, self.at[1] + self.offset() * 350]
        return move


async def shoot(worker, vm, hits, started):
    async with slipstream.tunnel(worker, vm) as link:

        def send(*event):
            link.stdin.write(struct.pack("<iii", *event))

        async def drain():
            while await link.stdout.read(65536):
                pass

        link.stdin.write(b"a")
        reader = asyncio.create_task(drain())
        aim = Aim()
        # R starts a fresh measurement. A second R ends it.
        send(1, ord("r"), 1)
        send(1, ord("r"), 0)
        await link.stdin.drain()
        await asyncio.to_thread(worker.script, vm, CONTROLLED, "first control", timeout=5)
        control = time.monotonic() - started
        await asyncio.sleep(0.5)
        for _ in range(hits):
            send(3, *aim.step())
            send(2, 1, 1)
            send(2, 1, 0)
            await link.stdin.drain()
            await asyncio.sleep(0.7)
        send(1, ord("r"), 1)
        send(1, ord("r"), 0)
        await link.stdin.drain()
        await asyncio.sleep(0.5)
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        return control


def play(machine, hits):
    """Boot one private disk, play it with scripted input and read the guest's own clock."""
    started = time.monotonic()
    machine.open()
    machine.prepare()
    opened = time.monotonic()
    machine.start_copy()
    machine.check_copy()
    ready = time.monotonic()
    machine.offered = True
    control = asyncio.run(shoot(machine.worker, machine.vm, hits, started))
    text = machine.worker.script(machine.vm, READ, "scripted game", timeout=5)
    pace = re.findall(
        r"^Pace frames (\d+) p99 (\d+) worst (\d+) over33 (\d+) over50 (\d+)$", text, re.MULTILINE
    )
    # The first report covers the wait before the scripted game.
    frames, p99, worst, over33, over50 = map(int, pace[-1])
    found = re.findall(r"^Found effect (\d) create (\d+) draw (\d+)$", text, re.MULTILINE)
    result = {
        "openSeconds": round(opened - started, 3),
        "bootSeconds": round(ready - opened, 3),
        "readySeconds": round(ready - started, 3),
        "firstControlSeconds": round(control, 3),
        "irHits": sum(int(n) for n in re.findall(r"^ *(\d+) Shader cache hit", text, re.MULTILINE)),
        "firstUseMs": {
            RangeStore.variants[int(n) - 1]: {"create": int(c) / 1000, "draw": int(d) / 1000}
            for n, c, d in found
        },
        "frames": frames,
        "p99Ms": p99 / 1000,
        "worstMs": worst / 1000,
        "over33": over33,
        "over50": over50,
        # Writes to a copy-on-write disk stay in the VM process's own memory.
        **footprint(machine.worker.home),
        "bootId": machine.boot_id,
    }
    machine.pause()
    return result


def player(name, hits, shared):
    with closing(WindowsMachine(shared=shared)) as machine:
        result = play(machine, hits)
        store, point = range_shared.STORE, machine.point
        return {
            "player": name,
            **result,
            "generation": point.folder.name if point else None,
            "ready": store.names(point.effects) if point else [],
            "contributed": store.names(machine.found),
        }


def story(lock, shared):
    rows = []

    def step(row):
        rows.append(row)
        print(json.dumps(row), flush=True)

    for name, hits in (("Alice", 6), ("Bob", 10), ("Carol", 10)):
        # One short turn covers a game and the builder which follows it.
        with turn(lock):
            step(player(name, hits, shared))
            if name != "Carol":
                step(asyncio.run(range_shared.STORE.build()))
    return rows


def isolation():
    """A file on one player's disk must not reach a sibling, the parent or a later copy."""
    with range_shared.STORE.pinned() as point:
        expect(point, "Build a generation first")
        before = [community.stamp(point.folder / f) for f in point.store.files]
        marker = "marker-" + secrets.token_hex(24)
        with closing(WindowsMachine(point=point)) as one, closing(WindowsMachine(point=point)) as two:
            for machine in (one, two):
                machine.open()
                machine.start_copy()
                machine.check_copy()
            expect(one.worker.script(one.vm, MARK, "mark", marker) == marker, "Marker not written")
            expect(
                two.worker.script(two.vm, SEARCH, "search").strip() == "clean", "A sibling sees the marker"
            )
            nets = [m.worker.record("networks", "graphics") for m in (one, two)]
            expect(nets[0]["serial"] != nets[1]["serial"], "Copies share a network")
            expect(not any(n["internet"] for n in nets), "A copy has internet access")
            expect(one.boot_id != two.boot_id, "Copies share a kernel")
            one.discard()
            one.start_copy()
            one.check_copy()
            expect(
                one.worker.script(one.vm, SEARCH, "search").strip() == "clean",
                "A later copy sees the marker",
            )
        with (point.folder / "volume.ext4").open("rb") as image:
            tail = b""
            while chunk := image.read(16 << 20):
                expect(marker.encode() not in tail + chunk, "The shared disk has the marker")
                tail = chunk[-64:]
        expect(
            before == [community.stamp(point.folder / f) for f in point.store.files],
            "The shared disk changed",
        )
    return {"isolation": "passed", "copies": 3}


class Trial(WindowsMachine):
    """Use one starting disk but choose separately which pipelines to prepare."""

    def __init__(self, point, prepare):
        super().__init__(shared="use" if point is None else "off", point=point)
        self.prepared = prepare

    def weather_script(self):
        return f"echo {self.prepared} > /opt/venus/effects\n"


def compare(lock, runs):
    """Separate DXVK's saved shaders from the Vulkan pipelines each boot creates."""
    original = range_shared.STORE
    rows = {"startup": [], "boot-same": [], "ir-only": [], "shared-disk": []}
    with original.pinned() as point:
        expect(point and point.effects == original.all, "Prepare both variants first")
        for run in range(runs):
            order = list(rows)
            random.Random(run).shuffle(order)
            with turn(lock):
                for arm in order:
                    source = point if arm in ("ir-only", "shared-disk") else None
                    mask = original.all if arm in ("boot-same", "shared-disk") else 0
                    if source is None:
                        # An empty store means the ordinary disk.
                        range_shared.STORE = RangeStore(original.root / "none")
                    try:
                        with closing(Trial(source, mask)) as machine:
                            rows[arm].append(play(machine, 10))
                    finally:
                        range_shared.STORE = original
                    print(run, arm, json.dumps(rows[arm][-1]), flush=True)
    keys = (
        "readySeconds",
        "firstControlSeconds",
        "p99Ms",
        "worstMs",
        "over33",
        "over50",
        "irHits",
        "anonymousMiB",
        "privateFilesMiB",
    )
    summary = {
        arm: {k: statistics.median(r[k] for r in found) for k in keys} for arm, found in rows.items()
    }
    return {"runs": rows, "median": summary}


def run(args):
    results = {}
    original = range_shared.STORE
    try:
        for group in ("contribute", "use"):
            range_shared.STORE = RangeStore(Path(tempfile.mkdtemp(dir=venus.LAB, prefix="community-test-")))
            label = "control" if group == "use" else "community"
            print(f"== {label}", flush=True)
            results[label] = story(args.lock, group)
            if group == "contribute":
                with turn(args.lock):
                    results["isolation"] = isolation()
                print(json.dumps(results["isolation"]), flush=True)
                results["compare"] = compare(args.lock, args.runs)
                print(json.dumps(results["compare"]["median"], indent=1), flush=True)
            discard(range_shared.STORE.root)
            args.out.write_text(json.dumps(results, indent=1) + "\n")
        carol = results["community"][-1]
        expect(carol["ready"] == list(RangeStore.variants), "Carol's disk was not prepared for both")
        expect(not carol["firstUseMs"], "Carol compiled during play")
        expect(
            results["control"][-1]["firstUseMs"].keys() == set(RangeStore.variants), "Unexpected control"
        )
    finally:
        if range_shared.STORE is not original:
            discard(range_shared.STORE.root)
            range_shared.STORE = original


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, help="An existing lock file shared with other GPU trials")
    parser.add_argument("--runs", type=int, default=5, choices=range(1, 21))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    run(args)


if __name__ == "__main__":
    main()
