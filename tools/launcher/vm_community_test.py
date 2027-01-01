"""Fly as Alice, Bob and Carol, with a clean builder between their games.

Uses temporary shared starts and disposable, offline VMs. The builder also
runs for a control group whose players never contribute a discovery.
"""

import argparse
import asyncio
import json
import os
import secrets
import tempfile
import time
from pathlib import Path

from tools import slipstream
from tools.launcher import flight_cache, flight_shared
from tools.launcher.flight_shared import FlightStore
from tools.launcher.flight_vm import FlightMachine, FlightState
from tools.launcher.shader_bench import discard, fly, turn
from tools.launcher.worker import flight_worker

IDENTITY = """cat /proc/sys/kernel/random/uuid
hostname
cat /sys/class/net/eth0/address
ip -4 -o address show dev eth0 2>/dev/null | awk '{print $4}'
head -c 32 /dev/urandom | sha256sum
cat /etc/machine-id 2>/dev/null || true"""
WRITE = """printf %s "$1" > /opt/quay/private-marker
sync
printf %s "$1" > /dev/shm/private-marker
cat /opt/quay/private-marker /dev/shm/private-marker"""
SEARCH = """for path in /opt/quay/private-marker /dev/shm/private-marker; do
    test ! -e "$path" || { echo found; exit 0; }
done
echo clean"""


def expect(value, message):
    if not value:
        raise RuntimeError(message)


async def player(name, seconds, shared):
    """Open exactly as the library does, then play through the guest's own controls."""
    started = time.monotonic()
    machine = FlightMachine(keep=False, shared=shared)
    try:
        await machine.open()
        await machine.prepare()
        await machine.create()
        result = await fly(machine.engine, machine.vm, seconds, started=started)
        # The library reads the same reports through its own parser.
        state = FlightState(machine.discovered)
        async with slipstream.tunnel(machine.engine, machine.vm) as link:
            reader = asyncio.create_task(state.receive(link))
            async with asyncio.timeout(5):
                await state.changed.wait()
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
        expect(result["zeroProgress"], f"{name} did not start with an unplayed race")
        point = machine.prepared
        result.update(
            player=name,
            forked=machine.cloned,
            generation=point.folder.name if point else None,
            ready=flight_shared.STORE.names(point.effects) if point else [],
            discovered=flight_shared.STORE.names(machine.found),
        )
        return result
    finally:
        await machine.close()


async def story(lock, shared):
    rows = []

    async def step(work):
        with turn(lock):
            result = await work()
        rows.append(result)
        print(json.dumps(result), flush=True)
        return result

    await step(flight_shared.STORE.build)
    for name, seconds in (("Alice", 7), ("Bob", 17), ("Carol", 17)):
        await step(lambda name=name, seconds=seconds: player(name, seconds, shared))
        if name != "Carol":
            await step(flight_shared.STORE.build)
    return rows


def contains(path, needle):
    """Search a whole sparse file, including matches across two reads."""
    tail = b""
    with path.open("rb") as file:
        while chunk := file.read(16 << 20):
            if needle in tail + chunk:
                return True
            tail = chunk[-len(needle) :]
    return False


async def isolation():
    """Two forks at once, then a later one. A marker must stay in the fork that wrote it."""
    with flight_shared.STORE.pinned() as point:
        expect(point, "Build a generation first")
        before = {f: (point.folder / f).stat().st_mtime_ns for f in FlightStore.files}
        async with flight_worker(flight_cache.RENDERER, point=point) as home:
            async with slipstream.library_engine(home) as one, slipstream.library_engine(home) as two:
                forks = []
                for engine in (one, two):
                    start = time.monotonic()
                    vm = engine.reserve("s")
                    await point.clone(engine, vm)
                    forks.append((engine, vm, round(time.monotonic() - start, 3)))
                facts = [(await engine.script(vm, IDENTITY)).split("\n") for engine, vm, _ in forks]
                records = [await engine.record("machines", vm) for engine, vm, _ in forks]
                networks = [await engine.record("networks", engine.prefix) for engine, _, _ in forks]
                expect(records[0]["name"] != records[1]["name"], "Forks share a machine name")
                expect(records[0]["disk"] != records[1]["disk"], "Forks share a disk")
                expect(networks[0]["serial"] != networks[1]["serial"], "Forks share a network")
                expect(not any(n["internet"] for n in networks), "A fork has internet access")
                expect(facts[0][0] != facts[1][0], "Forks generated the same UUID")
                expect(
                    facts[0][-3] != facts[1][-3] or facts[0][4] != facts[1][4], "Forks share random bytes"
                )
                marker = "marker-" + secrets.token_hex(24)
                engine, vm, _ = forks[0]
                expect((await engine.script(vm, WRITE, marker)).count(marker) == 2, "Marker not written")
                other, sibling, _ = forks[1]
                expect(
                    (await other.script(sibling, SEARCH)).strip() == "clean", "A sibling sees the marker"
                )
                # Both races advance on their own, at the same time.
                flights = await asyncio.gather(
                    fly(engine, vm, 6, started=time.monotonic()),
                    fly(other, sibling, 6, started=time.monotonic()),
                )
                expect(all(f["zeroProgress"] for f in flights), "A fork inherited progress")
                await asyncio.gather(*(e.api(f"machines/{v}/pause", {}) for e, v, _ in forks))
                needle = marker.encode()
                files = {
                    "writer memory": home / "machines" / vm / "ram.raw",
                    "writer disk": home / "disks" / vm / "volume.ext4",
                    "sibling memory": home / "machines" / sibling / "ram.raw",
                    "sibling disk": home / "disks" / sibling / "volume.ext4",
                    **{"staged " + f: home / "points" / point.name / f for f in flight_cache.FILES},
                    **{"parent " + f: point.folder / f for f in FlightStore.files},
                }
                found = {}
                for label, path in files.items():
                    found[label] = await asyncio.to_thread(contains, path, needle)
                expect(found["writer memory"] and found["writer disk"], "The search missed the marker")
                expect(sum(found.values()) == 2, f"The marker escaped: {found}")
                later = one.reserve("s")
                await point.clone(one, later)
                expect((await one.script(later, SEARCH)).strip() == "clean", "A later fork sees the marker")
                await one.api(f"machines/{later}/pause", {})
                for path in (home / "machines" / later / "ram.raw", home / "disks" / later / "volume.ext4"):
                    expect(
                        not await asyncio.to_thread(contains, path, needle), "A later fork has the marker"
                    )
        after = {f: (point.folder / f).stat().st_mtime_ns for f in FlightStore.files}
        expect(before == after, "A session changed the shared generation")
        return {
            "forkSeconds": [f[2] for f in forks],
            "identities": facts,
            "openingFrame": "identical",
            "marker": found,
            "together": flights,
        }


async def run(args):
    root = slipstream.GAME / "shader-bench"
    root.mkdir(mode=0o700, exist_ok=True)
    results = {}
    original = flight_shared.STORE
    try:
        for group in ("use", "contribute"):
            flight_shared.STORE = FlightStore(Path(tempfile.mkdtemp(dir=root)))
            label = "control" if group == "use" else "community"
            print(f"== {label}", flush=True)
            results[label] = await story(args.lock, group)
            if group == "contribute":
                with turn(args.lock):
                    results["isolation"] = await isolation()
                print(json.dumps(results["isolation"], indent=1), flush=True)
            discard(flight_shared.STORE.root)
            args.out.write_text(json.dumps(results, indent=1) + "\n")
        carol = results["community"][-1]
        expect(carol["ready"] == list(FlightStore.variants), "Carol's fork was not prepared for both")
        expect(not carol["discovered"] and not carol["compileMs"], "Carol compiled during play")
        expect(
            results["control"][-1]["compileMs"].keys() == set(FlightStore.variants), "Unexpected control"
        )
    finally:
        if flight_shared.STORE is not original:
            discard(flight_shared.STORE.root)
            flight_shared.STORE = original


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, help="An existing lock file shared with other GPU trials")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
