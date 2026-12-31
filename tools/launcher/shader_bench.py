"""Compare ways to have Slipstream's weather shaders ready, in disposable VMs.

Every trial starts a new private worker and flies the same course with the
same held key. Nothing here touches the shared starts used by the library.
"""

import argparse
import asyncio
import contextlib
import fcntl
import hashlib
import json
import math
import os
import random
import shutil
import statistics
import struct
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from serve.virtax import LAUNCH, Virtax
from tools import slipstream
from tools.launcher import community, flight_cache, vm_demo
from tools.launcher.worker import flight_worker

HZ = 120
BOOST = 16
# Boosting passes the first aurora at 5 seconds and the tempest at 14.
COURSE = 17
WARM_DISK = "warm"
# Ubuntu's Mesa keeps its own translated shaders here if it has a folder.
GUEST_CACHE = "/opt/quay/mesa-cache"


@contextlib.contextmanager
def turn(path, *, seconds=3600):
    """Hold the host's shared trial lock through cleanup. Never replace the file."""
    with contextlib.ExitStack() as stack:
        if path:
            lock = stack.enter_context(path.open("r+"))
            start = time.monotonic()
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    vm_demo.check_idle()
                    if os.getloadavg()[0] < os.cpu_count() / 2:
                        break
                    fcntl.flock(lock, fcntl.LOCK_UN)
                except BlockingIOError:
                    pass
                except RuntimeError:
                    fcntl.flock(lock, fcntl.LOCK_UN)
                if time.monotonic() - start > seconds:
                    raise TimeoutError("The host stayed busy")
                time.sleep(1)
        else:
            vm_demo.check_idle()
        yield


def gpu_busy():
    out = subprocess.run(
        ["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
        capture_output=True,
        text=True,
        timeout=10,
    ).stdout.strip()
    return int(out) if out.isdecimal() else None


def percentile(values, q):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * q / 100) - 1)]


def footprint(home):
    """Resident memory of one private worker, and the RAM-backed files it holds."""
    kinds = {"RssAnon": 0, "RssShmem": 0}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        with contextlib.suppress(OSError):
            if os.fsencode(home) in (entry / "cmdline").read_bytes():
                for line in (entry / "status").read_text().splitlines():
                    name, _, value = line.partition(":")
                    if name in kinds:
                        kinds[name] += int(value.split()[0]) >> 10
    files = sum(p.lstat().st_blocks * 512 for p in home.rglob("*") if p.is_file() and not p.is_symlink())
    return {"anonymousMiB": kinds["RssAnon"], "privateFilesMiB": files >> 20}


async def fly(engine, vm, seconds, *, started):
    """Hold boost from the opening frame. Return guest frame times and first control."""
    rows = []
    async with slipstream.tunnel(engine, vm) as link:
        link.stdin.write(struct.pack("<IIII", HZ, 0x80000000, 7, BOOST))
        await link.stdin.drain()
        control = None
        while True:
            line = await asyncio.wait_for(link.stdout.readline(), 10)
            row = [int(x) for x in line.split()]
            if len(row) != 14:
                raise RuntimeError("The flight ended early")
            if not rows:
                clean = row[2] == 0 and row[3] == 0 and row[9] < 100
            if control is None and row[1] == 7:
                # The guest reports a frame once it is on its monitor.
                await engine.screen(vm)
                control = time.monotonic() - started
            rows.append(row)
            if row[9] >= seconds * 1000:
                break
    return summarize(rows, control, clean)


def summarize(rows, control, clean):
    # The first interval includes the time before the viewer connected.
    frames = [row[13] / 1000 for row in rows[1:]]
    compiled = {community.VARIANTS[row[10] - 1]: round(row[12] / 1000, 1) for row in rows if row[12]}
    # The slowest frame around the first appearance of each variant.
    entry = {}
    for i, row in enumerate(rows):
        if row[10] and rows[i - 1][10] != row[10]:
            entry[community.VARIANTS[row[10] - 1]] = round(max(r[13] for r in rows[i : i + 5]) / 1000, 1)
    return {
        "zeroProgress": clean,
        "firstControlSeconds": round(control, 3),
        "frames": len(frames),
        "compileMs": compiled,
        "entryMs": entry,
        "p50Ms": round(statistics.median(frames), 2),
        "p99Ms": round(percentile(frames, 99), 2),
        "p999Ms": round(percentile(frames, 99.9), 2),
        "worstMs": round(max(frames), 1),
        "over33": sum(f > 33 for f in frames),
        "over50": sum(f > 50 for f in frames),
    }


class Disk:
    """A stopped builder's disk, with Mesa installed and its shader cache filled."""

    def __init__(self, path):
        self.path = path

    @staticmethod
    def copy(source, dest):
        dest.mkdir(mode=0o700, parents=True)
        files = [source / name for name in ("config.json", "volume.ext4")]
        subprocess.run(["/usr/bin/cp", "--sparse=always", "--", *files, dest], check=True, timeout=60)

    def stage(self, home):
        self.copy(self.path, home / "disks" / WARM_DISK)
        (home / "disks" / WARM_DISK / "volume.ext4").chmod(0o600)

    async def boot(self, engine, effects):
        vm = engine.reserve("s")
        await engine.api(
            "machines",
            {
                "name": vm,
                "disk": WARM_DISK,
                "network": engine.prefix,
                "network_serial": engine.net_serial,
                "cpus": 2,
                "memory_mib": slipstream.LIBRARY_MEMORY,
                "command": ["/bin/sh", "-ec", LAUNCH, "ptm", *community.arguments(effects)],
            },
            timeout=600,
        )
        script = "cd /opt/quay\nfor i in $(seq 1 2000); do test ! -s reply || { cat reply; exit 0; }; sleep .01; done; exit 1"
        reply = await engine.script(vm, script)
        if not reply.rstrip().endswith(f"(library 3 effects {effects})"):
            raise RuntimeError("Unexpected warmed disk")
        return vm


async def build_disk(path):
    """Exercise the variants on a clean disk, stop the VM, then keep only the disk."""
    async with flight_worker(flight_cache.RENDERER) as home, Virtax(home) as engine:
        vm = engine.reserve("s")
        extra = community.arguments(community.ALL)
        await engine.boot(vm, None, None, extra, memory_mib=slipstream.LIBRARY_MEMORY)
        for name in ("game", "flight.frag"):
            await engine.send(vm, slipstream.GAME / name, "/opt/quay/" + name)
        cached = f"mkdir -p {GUEST_CACHE}\nexport XDG_CACHE_HOME={GUEST_CACHE}\nexec ./flight"
        # The game reports ready after its first use of every variant. Give
        # Mesa's cache thread a moment, and never keep the ready file.
        script = f"""{slipstream.LIBRARY_RUNTIME.replace("exec ./flight", cached)}
cd /opt/quay
chmod 755 game
touch start
for i in $(seq 1 400); do test ! -s reply || break; sleep .05; done
test -s reply
sleep 2
rm reply
find {GUEST_CACHE} -type f | wc -l
sync"""
        files = int((await engine.script(vm, script, timeout=120)).split()[-1])
        if not files:
            raise RuntimeError("Mesa kept no shader cache in the guest")
        await engine.api(f"machines/{vm}/stop", {})
        if (await engine.record("machines", vm))["phase"] != "stopped":
            raise RuntimeError("The disk builder did not stop")
        await asyncio.to_thread(Disk.copy, home / "disks" / vm, path)
        config = json.loads((path / "config.json").read_text())
        (path / "config.json").write_text(json.dumps({**config, "name": WARM_DISK}))
        return files


async def build_point(path, effects):
    """Use the library's own builder and checks, without publishing the result."""
    expected = community.key(community.identity())
    made = await community.produce(effects, expected)
    await community.rehearse(made, expected)
    os.replace(made, path)
    return community.Generation.open(path, expected)


async def fill_driver(path):
    """Fill a driver cache with the same shaders in an unattended VM."""
    path.mkdir(mode=0o700)
    async with flight_worker(flight_cache.RENDERER, driver_cache=path) as home, Virtax(home) as engine:
        await slipstream.boot(engine, library=True, effects=community.ALL)
    if not any(path.rglob("*.bin")):
        raise RuntimeError("The driver kept no shader cache")


@dataclass
class Assets:
    points: dict
    driver: Path
    costs: dict

    @classmethod
    async def prepare(cls, folder):
        costs, points = {}, {}

        async def timed(name, work):
            start = time.monotonic()
            points[name] = result = await work
            costs[name] = {"seconds": round(time.monotonic() - start, 2)}
            return result

        await timed("fork-startup", build_point(folder / "startup", 0))
        await timed("fork-same", build_point(folder / "same", community.ALL))
        await timed("disk", build_disk(folder / "disk"))
        await timed("driver", fill_driver(folder / "driver"))
        for name, path in (("fork-startup", "startup"), ("fork-same", "same"), ("disk", "disk")):
            costs[name]["bytes"] = community.usage(folder / path)
        costs["driver"]["bytes"] = community.usage(folder / "driver")
        points["disk-same"] = points["disk"] = Disk(folder / "disk")
        points.pop("driver")
        return cls(points, folder / "driver", costs)


async def trial(arm, driver, assets):
    """One new worker and one VM. The clock starts before the worker does."""
    warm = assets.driver if driver == "warm" else None
    with tempfile.TemporaryDirectory(prefix="shader-driver-") as scratch:
        # Each worker writes to its own copy, so no arm can warm a later one.
        cache = Path(scratch) / "gl" if warm else None
        if warm:
            shutil.copytree(warm, cache)
        started = time.monotonic()
        point = assets.points.get(arm)
        async with flight_worker(flight_cache.RENDERER, point=point, driver_cache=cache) as home:
            async with Virtax(home) as engine:
                if arm.startswith("fork"):
                    vm = engine.reserve("s")
                    opening = await point.clone(engine, vm)
                elif arm.startswith("disk"):
                    vm = await point.boot(engine, community.ALL if arm.endswith("same") else 0)
                    opening = await engine.screen(vm)
                else:
                    effects = community.ALL if arm.endswith("same") else 0
                    vm = await slipstream.boot(engine, library=True, effects=effects)
                    opening = await engine.screen(vm)
                result = await fly(engine, vm, COURSE, started=started)
                result.update(
                    arm=arm,
                    driver=driver,
                    opening=hashlib.sha256(opening).hexdigest(),
                    load=round(os.getloadavg()[0], 1),
                    gpuBusy=gpu_busy(),
                    **footprint(home),
                )
                return result


ARMS = ("boot", "boot-same", "fork-startup", "fork-same", "disk", "disk-same")
FIELDS = (
    "firstControlSeconds",
    "p50Ms",
    "p99Ms",
    "worstMs",
    "over33",
    "over50",
    "anonymousMiB",
    "privateFilesMiB",
)


def summary(rows):
    out = {}
    for driver in ("none", "warm"):
        for arm in ARMS:
            good = [r for r in rows if r["arm"] == arm and r["driver"] == driver and "error" not in r]
            if not good:
                continue
            row = {"trials": len(good)}
            row["failed"] = sum(r["arm"] == arm and r["driver"] == driver and "error" in r for r in rows)
            for name in FIELDS:
                values = [r[name] for r in good]
                row[name] = [round(statistics.median(values), 2), min(values), max(values)]
            for name in ("compileMs", "entryMs"):
                row[name] = {
                    v: round(statistics.median(found), 1)
                    for v in community.VARIANTS
                    if (found := [r[name][v] for r in good if v in r[name]])
                }
            out[f"{arm}/{driver}"] = row
    return out


async def run(args):
    results = {"course": COURSE, "hz": HZ, "seed": args.seed, "trials": [], "costs": {}}

    def save():
        results["summary"] = summary(results["trials"])
        args.out.write_text(json.dumps(results, indent=1) + "\n")

    root = slipstream.GAME / "shader-bench"
    root.mkdir(mode=0o700, exist_ok=True)
    community.ROOT = Path(tempfile.mkdtemp(dir=root))
    try:
        community.prepare_root()
        with turn(args.lock):
            assets = await Assets.prepare(community.ROOT)
        results["costs"] = assets.costs
        save()
        order = random.Random(args.seed)
        for block in range(args.runs):
            cells = [(arm, driver) for arm in ARMS for driver in ("none", "warm")]
            order.shuffle(cells)
            for part in range(0, len(cells), 4):
                with turn(args.lock):
                    for arm, driver in cells[part : part + 4]:
                        try:
                            async with asyncio.timeout(120):
                                row = await trial(arm, driver, assets)
                        except Exception as exc:
                            row = {
                                "arm": arm,
                                "driver": driver,
                                "error": f"{type(exc).__name__}: {exc}"[:300],
                            }
                        row["block"] = block
                        results["trials"].append(row)
                        print(json.dumps(row), flush=True)
                        save()
    finally:
        for path in community.ROOT.rglob("*"):
            if path.is_dir():
                path.chmod(0o700)
        shutil.rmtree(community.ROOT)
    print(json.dumps(results["summary"], indent=1))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=6, choices=range(1, 21))
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--lock", type=Path, help="An existing lock file shared with other GPU trials")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
