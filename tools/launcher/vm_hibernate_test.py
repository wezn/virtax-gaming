"""Measure a played Slipstream checkpoint in a disposable worker on an idle GB10.

This is a hardware test. Only the built-in offline game is eligible. There is
no external archive input, account, browser session or route to a live VM.
"""

import argparse
import asyncio
import hashlib
import json
import os
import re
import secrets
import signal
import struct
import subprocess
import sys
import tempfile
import time
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, replace
from pathlib import Path

from serve import runtimes, storage
from serve.game import ROOT
from serve.library import StorageFull
from serve.virtax import HOME, IMAGE
from tools import slipstream
from tools.launcher import capacity_host, flight_cache, flight_delta, flight_save, identity, vm_demo
from tools.launcher.flight_vm import FlightMachine
from tools.stage import CHECKOUT, STAGE

# The guest's page cache also survives a full RAM snapshot. Re-read the
# file using direct I/O so cached data cannot hide a missing disk write.
DISK = (
    'cd /opt/quay && test "$(stat -c %s .disk-proof)" = 8192 && '
    "dd if=.disk-proof iflag=direct bs=8192 count=1 status=none | sha256sum"
)
CONTROL = struct.Struct("<II")
MAX_ARCHIVE = 2 << 30


class CheckFailure(ValueError):
    """Only fixed test messages may reach the terminal."""


class DamagedArchive(CheckFailure):
    pass


class DifferentFlight(CheckFailure):
    pass


def require(ok, reason):
    if not ok:
        raise CheckFailure(reason)


def ms(start):
    return round((time.monotonic() - start) * 1000, 1)


@dataclass(frozen=True, repr=False)
class Proof:
    """These private comparison values must never enter the report or the restore input."""

    flight: bytes
    disk: str
    picture: bytes


def picture(raw):
    require(
        len(raw) == slipstream.LIBRARY_PICTURE
        and raw.startswith(slipstream.LIBRARY_HEADER)
        and slipstream.library_serial(raw),
        "No played frame",
    )
    return hashlib.sha256(raw).digest()


async def hud(link):
    row = list(map(int, (await asyncio.wait_for(link.stdout.readline(), 3)).split()))
    require(len(row) == 10, "Missing game telemetry")
    return row


async def paused(source):
    state = await source.engine.record("machines", source.vm)
    require(state["phase"] == "paused", "Lost the paused source")


async def play(source, gates):
    clean = flight_cache.current()
    require(clean and source.save_build, "Prepare a save-aware Slipstream first")
    # Take a private copy. Do not use the normal invalidation or fresh boot fallback.
    await source.start_worker(clean)
    source.vm = source.engine.reserve("s")
    await clean.clone(source.engine, source.vm)
    disk_path = source.engine.home / "disks" / source.vm / "volume.ext4"
    require(
        storage.regular(disk_path)
        and disk_path.stat().st_size == (flight_cache.ROOT / "boot.ext4").stat().st_size,
        "This trial needs a complete copy of the clean boot disk",
    )
    await source.engine.api(f"points/{clean.name}", delete=True)
    await flight_save.verify_guest(source.engine, source.vm, source.save_build)
    disk = await source.engine.script(
        source.vm,
        "cd /opt/quay && test ! -e .disk-proof && umask 077 && "
        "dd if=/dev/urandom of=.disk-proof bs=8192 count=1 status=none conv=fsync && "
        'test "$(stat -c %s .disk-proof)" = 8192 && sha256sum < .disk-proof',
        timeout=5,
    )
    require(re.fullmatch(r"[a-f0-9]{64}  -\n", disk), "Missing private disk marker")
    async with slipstream.tunnel(source.engine, source.vm) as link:
        require(await flight_save.exchange(link, play=True) is None, "Expected an unplayed start")
        link.stdin.write(CONTROL.pack(1, 16))  # Boost through the first gate.
        async with asyncio.timeout(45):
            while (await hud(link))[2] < gates:
                pass
        link.stdin.write(CONTROL.pack(2, 18))
        for _ in range(11):
            await hud(link)
        data = await flight_save.exchange(link)
        flight_save.validate(data)
    x, _, _, _, _, _, _, count, hits, _, _, _ = flight_save.FLIGHT.unpack(data)
    require(x > 0 and count == gates and hits, "Expected a played race with a score")
    await source.pause()
    return Proof(data, disk, picture(await source.engine.screen(source.vm)))


async def verify(machine, expected, *, start=None):
    """Read played RAM, disk and graphics. Never import the saved flight into a test copy."""
    if start is None:
        start = time.monotonic()
    engine, vm = machine.engine, machine.vm
    require(picture(await engine.screen(vm)) == expected.picture, "Different scanout")
    times = {"scanout_ms": ms(start)}
    require(await engine.script(vm, DISK, timeout=5) == expected.disk, "Different disk")
    times["direct_disk_match"] = True
    await flight_save.verify_guest(engine, vm, machine.save_build)
    async with slipstream.tunnel(engine, vm) as link:
        if await flight_save.exchange(link, play=True) != expected.flight:
            raise DifferentFlight("Different flight")
        saved = flight_save.FLIGHT.unpack(expected.flight)
        first = await hud(link)
        require(
            first[2:4] == list(saved[7:9])
            and first[5:7] == [1, 0]
            and first[8:] == [saved[9], int(saved[10] * 1000)],
            "Different HUD",
        )
        # Acknowledge the frozen picture and send a new boost and turn.
        link.stdin.write(CONTROL.pack(2, 0x80000040) + CONTROL.pack(3, 18))
        async with asyncio.timeout(5):
            while True:
                row = await hud(link)
                if (
                    row[1] == 3
                    and row[6] == 18
                    and row[9] > first[9]
                    and slipstream.library_serial(await engine.screen(vm)) == row[0]
                ):
                    times["control_ms"] = ms(start)
                    break
        current = flight_save.FLIGHT.unpack(await flight_save.exchange(link))
        require(current[-1] == saved[-1] and current[2] > saved[2], "Game did not advance")
    return times


@dataclass(frozen=True)
class Pages:
    """What a changed-page archive needs besides its own bytes."""

    digest: str
    opening: flight_cache.Checkpoint
    point: str


def write_pages(folder, point, part, report, maximum):
    with storage.locked_dir(flight_cache.ROOT, shared=True):
        opening = flight_cache.inspect()
        require(opening, "The clean opening changed")
        report["changed_bytes"] = flight_delta.write(
            folder, flight_cache.ROOT, part, maximum=maximum, reserve=6 << 30
        )
    return Pages(runtimes.checksum(part), opening, point)


async def capture(source, path, report, *, maximum=MAX_ARCHIVE, pages=False):
    await paused(source)
    engine = source.engine
    info = json.loads(await engine.renderer(source.vm, b"I"))
    require(info["checkpointable"] is True, "This VirGL journal cannot be captured")
    report["journal_bytes"] = info["journal_bytes"]
    start = time.monotonic()
    point, _ = await engine.capture(source.vm)
    try:
        await paused(source)
        folder = engine.home / "points" / point
        flight_cache.validate(folder, point)
        report["capture_ms"] = ms(start)
        part = path.with_suffix(".part")
        try:
            if pages:
                digest = await asyncio.to_thread(write_pages, folder, point, part, report, maximum)
            else:
                digest = await engine.write_archive(point, part, maximum=maximum, reserve=6 << 30)
        except StorageFull:
            report["write_limit_bytes"] = maximum
            raise
        os.replace(part, path)
        storage.sync_dir(path.parent)
        report["archive_bytes"] = path.stat().st_size
        report["archive_blocks_bytes"] = path.stat().st_blocks * 512
        report["capture_and_write_ms"] = ms(start)
        return digest
    finally:
        await engine.discard(point)


class Archive:
    def stage(self, home):
        # Use an empty worker. The archive supplies its own boot disk.
        return None


class Rebuilt:
    """Stage the played point in an empty worker from the opening and its changed pages."""

    def __init__(self, path, pages):
        self.path, self.pages = path, pages

    def stage(self, home):
        with storage.locked_dir(flight_cache.ROOT, shared=True):
            require(flight_cache.inspect() == self.pages.opening, "The clean opening changed")
            dest = home / "points" / self.pages.point
            dest.mkdir(mode=0o700, parents=True)
            flight_cache.copy(flight_cache.ROOT, dest, 0o600)
        flight_delta.apply(self.path, dest)
        flight_cache.validate(dest, self.pages.point)


async def restore(path, digest, build, expected):
    start = time.monotonic()
    pages = digest if isinstance(digest, Pages) else None
    if pages:
        digest = pages.digest
    if (
        not storage.regular(path)
        or path.stat().st_mode & 0o777 != 0o600
        or not 0 < path.stat().st_size <= MAX_ARCHIVE
        or await asyncio.to_thread(runtimes.checksum, path) != digest
    ):
        raise DamagedArchive("Archive readback failed")
    times = {"checksum_ms": ms(start)}
    async with worker(build) as copy:
        await copy.start_worker(Rebuilt(path, pages) if pages else Archive())
        point = pages.point if pages else await copy.engine.load_archive(path)
        times["through_import_ms"] = ms(start)
        copy.vm = copy.engine.reserve("s")
        if pages:
            # The worker found this point at startup. Its tracked list only
            # covers points it captured or imported itself.
            await copy.engine.api(
                f"points/{point}/clone",
                {"name": copy.vm, "network": copy.engine.prefix, "network_serial": copy.engine.net_serial},
            )
        else:
            await copy.engine.clone(point, copy.vm)
        times.update(await verify(copy, expected, start=start))
        if pages:
            await copy.engine.api(f"points/{point}", delete=True)
        else:
            await copy.engine.discard(point)
    return times


@asynccontextmanager
async def worker(build):
    machine = FlightMachine(keep=False, save_build=build)
    try:
        yield machine
    finally:
        await machine.close()


async def handoff(source, path, expected, report, fault, pages=False):
    """Only a verified, playable second worker permits retirement of the source."""
    started = time.monotonic()
    try:
        maximum = 4096 if fault == "limit" else MAX_ARCHIVE
        digest = await capture(source, path, report, maximum=maximum, pages=pages)
        if fault == "corrupt":
            # Damage only this test's own archive, after writing the checksum.
            with path.open("r+b") as file:
                original = file.read(1)
                file.seek(0)
                file.write(bytes([original[0] ^ 1]))
                file.flush()
                os.fsync(file.fileno())
        proof = expected
        if fault == "marker":
            # The archive and actual guests stay intact. Make only the verifier
            # expect a different private marker with the same score and position.
            changed = expected.flight[:-1] + bytes([expected.flight[-1] ^ 1])
            proof = replace(expected, flight=changed)
        report["verification"] = await restore(path, digest, source.save_build, proof)
        await paused(source)
        require(not fault, "Fault did not prevent handoff")
        report["handoff_ms"] = ms(started)
        return digest
    except Exception as exc:
        await paused(source)
        await source.resume()
        report["fallback"] = await verify(source, expected)
        report["source_regained_control"] = True
        if (
            (fault == "marker" and isinstance(exc, DifferentFlight))
            or (fault == "corrupt" and isinstance(exc, DamagedArchive))
            or (
                fault == "limit"
                and isinstance(exc, StorageFull)
                and report.get("write_limit_bytes") == 4096
            )
        ):
            return None
        raise


async def usage(group):
    await asyncio.sleep(0.25)
    return {k: v for k, v in capacity_host.group_usage(group).items() if k.endswith("_mib")}


async def trial(group, root, gates, fault, pages=False):
    path = root / "played.vxpt"
    clean = flight_cache.current()
    require(clean, "Prepare a clean checkpoint first")
    build = flight_save.build_id()
    report = {"fault": fault, "format": "changed-pages" if pages else "full"}
    async with worker(build) as source:
        expected = await play(source, gates)
        x, y, z, _, _, _, _, count, hits, _, elapsed, _ = flight_save.FLIGHT.unpack(expected.flight)
        report["played"] = dict(x=x, y=y, z=z, hits=hits, gates=count, elapsed=elapsed)
        # Independent small fallback. It is never passed to the archive importer.
        player = "u" + secrets.token_hex(6)
        identity.provision(root, {"player": player, "role": "player", "games": ["slipstream"]})
        slot = flight_save.Slot(root / player, player, build)
        slot.save(expected.flight, "")
        revision = slot.describe()["revision"]
        require(slot.load(revision) == expected.flight, "Missing game save")
        before = report["paused"] = await usage(group)
        digest = await handoff(source, path, expected, report, fault, pages)
        require(slot.load(revision) == expected.flight, "Lost the fallback save")
        retiring = time.monotonic()
    if fault is None:
        require(digest, "Missing verified archive")
        report["retire_ms"] = ms(retiring)
        # Ask Linux to evict this one private test archive. Never drop host caches.
        with path.open("rb") as file:
            os.posix_fadvise(file.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        after = report["disk_only"] = await usage(group)
        released = sum(before[k] - after[k] for k in ("anon_mib", "tmpfs_mib"))
        require(released > 0 and after["tmpfs_mib"] == 0, "VM memory still present")
        report["released_anon_tmpfs_mib"] = round(released, 1)
        report["from_disk"] = await restore(path, digest, build, expected)
    require(
        slot.load(revision) == expected.flight and flight_cache.current() == clean, "Lost a recovery path"
    )
    report["finished"] = await usage(group)
    return report


def run_unit(name, gates, fault, pages=False):
    # Measure only the test workers, the test process and their scratch files.
    relative = Path("/proc/self/cgroup").read_text().strip().split("::", 1)[1].lstrip("/")
    group = capacity_host.CGROUP / relative
    require(
        re.fullmatch("virtax-flight-test-[0-9a-f]{12}", name) and group.name == name + ".service",
        "Expected an isolated trial",
    )
    root = storage.LOCAL
    storage.private(root)
    require(not any(root.iterdir()), "Expected empty storage")
    report = asyncio.run(asyncio.wait_for(trial(group, root, gates, fault, pages), 180))
    print(json.dumps(report), flush=True)


def launch(gates, fault, pages=False):
    vm_demo.check_idle()
    active, total = capacity_host.cpu()
    time.sleep(1)
    host, _ = capacity_host.host_sample()
    busy, ticks = capacity_host.cpu()
    host["cpu_pct"] = 100 * (busy - active) / max(1, ticks - total)
    capacity_host.check(host, idle=True)
    vm_demo.check_idle()
    name = "virtax-flight-test-" + secrets.token_hex(6)
    with tempfile.TemporaryDirectory(dir=slipstream.GAME.parent, prefix="archive-test-") as root:
        fs = subprocess.check_output(["stat", "-f", "--format=%T", root], text=True).strip()
        require(fs in {"ext2/ext3", "xfs", "btrfs"}, "Use a disk-backed build directory")
        settings = dict(
            VIRTAX_SRC=CHECKOUT, VIRTAX_MESA=STAGE, VIRTAX_HOME=HOME, VIRTAX_IMAGE=IMAGE, PTM_STATE_DIR=root
        )
        child = subprocess.Popen(
            [
                "systemd-run",
                "--user",
                "--pipe",
                "--wait",
                "--collect",
                "--quiet",
                f"--unit={name}.service",
                f"--working-directory={ROOT}",
                f"--property=RuntimeDirectory={name}",
                "--property=RuntimeDirectoryMode=0700",
                "--property=UMask=0077",
                "--property=Type=exec",
                "--property=KillMode=mixed",
                "--property=MemoryHigh=6G",
                "--property=MemoryMax=8G",
                "--property=CPUQuota=600%",
                "--property=RuntimeMaxSec=220",
                "--property=TimeoutStopSec=40",
                "--property=TasksMax=4096",
                *(f"--setenv={key}={value}" for key, value in settings.items()),
                sys.executable,
                "-m",
                "tools.launcher.vm_hibernate_test",
                "--unit",
                name,
                "--gates",
                str(gates),
                *(["--fault", fault] if fault else []),
                *(["--changed-pages"] if pages else []),
            ],
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        # Keep the lock and private directory even if the operator sends
        # Ctrl+C. The unit itself has an absolute runtime and cleanup limit.
        try:
            child.wait()
        finally:
            if child.poll() is None:
                child.wait()
            deadline = time.monotonic() + 30
            while (vm_demo.RUNTIME / name).exists():
                require(time.monotonic() < deadline, "Test unit cleanup failed")
                time.sleep(0.1)
            vm_demo.check_idle()
        require(child.returncode == 0, "Played checkpoint trial failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, help="existing coordination file on a shared GPU host")
    parser.add_argument("--unit", help=argparse.SUPPRESS)
    parser.add_argument("--gates", type=int, default=1, choices=range(1, 23), metavar="1-22")
    parser.add_argument(
        "--fault", choices=("limit", "corrupt", "marker"), help="prove the paused source survives"
    )
    parser.add_argument(
        "--changed-pages", action="store_true", help="store only pages that differ from the clean opening"
    )
    args = parser.parse_args()
    os.umask(0o077)
    if args.unit:
        try:
            run_unit(args.unit, args.gates, args.fault, args.changed_pages)
        except CheckFailure as exc:
            raise SystemExit(str(exc)) from None
        except Exception as exc:
            # A worker exception can contain guest data or a private address.
            print("Checkpoint trial failed in the isolated worker", type(exc).__name__, file=sys.stderr)
            raise SystemExit(1) from None
    else:
        # Unwind through child.wait() on ordinary termination as on Ctrl+C.
        # A running systemd unit is independent of the launching process.
        signal.signal(signal.SIGTERM, signal.default_int_handler)
        with capacity_host.exclusive(args.lock) if args.lock else nullcontext():
            launch(args.gates, args.fault, args.changed_pages)
