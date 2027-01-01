"""Slipstream's weather, prepared in clean VirGL snapshots for later players."""

import argparse
import asyncio
import hashlib
import json
import os
import struct
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

from serve.storage import regular
from tools import slipstream
from tools.launcher import community, flight_cache
from tools.launcher.worker import flight_worker

# The host sends this record only to compare a variant at its fixed place.
REVIEW = 0x80000001
# The driver compiles for the host while a snapshot replays. Its own cache
# from the clean builder makes that quicker.
DRIVER = "driver.tar"
DRIVER_BYTES = 32 << 20


def arguments(effects):
    return ("--library", "--effects", str(effects))


def hidden(screen):
    """A digest of the picture without its frame counter, which always differs."""
    header = slipstream.LIBRARY_HEADER
    if len(screen) != slipstream.LIBRARY_PICTURE or not screen.startswith(header):
        raise RuntimeError("Expected a complete Slipstream picture")
    pixels = bytearray(screen[len(header) :])
    slipstream.hide_serial(pixels)
    return hashlib.sha256(pixels).hexdigest()


async def review(engine, vm, variant):
    """Draw one variant at its fixed place. Return the picture and the guest's report."""
    async with asyncio.timeout(30), slipstream.tunnel(engine, vm) as link:
        link.stdin.write(struct.pack("<II", variant, REVIEW))
        await link.stdin.drain()
        settled = 0
        while settled < 6:
            row = [int(x) for x in (await link.stdout.readline()).split()]
            if len(row) != 14:
                raise RuntimeError("Slipstream ended during its shader check")
            settled += row[10] == variant
        return hidden(await engine.screen(vm)), row


def pack(cache, path):
    """Keep only the shader files which NVIDIA's driver wrote for a clean builder."""
    files = sorted(p for p in cache.rglob("*") if p.suffix in (".bin", ".toc") and regular(p))
    if sum(p.stat().st_size for p in files) > DRIVER_BYTES:
        raise RuntimeError("Unexpected size of the driver's shader cache")
    with tarfile.open(path, "x") as archive:
        for file in files:
            archive.add(file, file.relative_to(cache))


@dataclass(frozen=True)
class Snapshot(community.Generation):
    def stage(self, home):
        # The worker receives its own files, including writable RAM.
        dest = home / "points" / self.name
        dest.mkdir(mode=0o700, parents=True)
        flight_cache.copy(self.folder, dest, 0o600)
        # This session's renderer can add to its own copy. It is deleted with
        # the worker and never read by another session.
        cache = home.parent / "driver"
        cache.mkdir(mode=0o700)
        with tarfile.open(self.folder / DRIVER) as archive:
            archive.extractall(cache, filter="data")
        return cache

    async def clone(self, engine, vm):
        await engine.api(
            f"points/{self.name}/clone",
            {"name": vm, "network": engine.prefix, "network_serial": engine.net_serial},
        )
        frame = await engine.screen(vm)
        if hashlib.sha256(frame).hexdigest() != self.opening:
            raise RuntimeError("Slipstream did not restore its clean opening frame")
        return frame


class FlightStore(community.Store):
    title = "slipstream"
    # The bit order matches weather[] in examples/slipstream/flight.c.
    variants = ("aurora", "tempest")
    files = (*flight_cache.FILES, DRIVER)
    generation = Snapshot

    def game_build(self):
        digest = hashlib.sha256()
        for name, _ in slipstream.LIBRARY_GAME:
            data = (slipstream.GAME / name).read_bytes()
            digest.update(struct.pack("<Q", len(data)) + data)
        return digest.hexdigest()

    def identity(self):
        return {**flight_cache.recipe(), "display": list(slipstream.LIBRARY_SIZE)}

    def validate(self, path, name, effects):
        flight_cache.validate(path, name, arguments(effects))

    async def pictures(self, engine, vm, mask):
        """Draw each variant. Also return the ones this guest had to compile now."""
        found, seen = 0, {}
        for i, name in enumerate(self.variants):
            if mask >> i & 1:
                seen[name], row = await review(engine, vm, i + 1)
                found |= self.bits(row[11])
        return seen, found

    async def produce(self, effects, expected):
        with tempfile.TemporaryDirectory(prefix="shader-driver-") as cache:
            return await self.capture(effects, expected, Path(cache))

    async def capture(self, effects, expected, cache):
        def fill(path):
            flight_cache.copy(home / "points" / name, path, 0o400)
            pack(cache, path / DRIVER)

        async with (
            flight_worker(flight_cache.RENDERER, driver_cache=cache) as home,
            slipstream.library_engine(home) as engine,
        ):
            await engine.check_room(1, captures=1)
            reference = await slipstream.boot(engine, library=True, effects=0)
            first = await engine.screen(reference)
            pictures, found = await self.pictures(engine, reference, effects)
            if found != effects or len(set(pictures.values())) != len(pictures):
                raise RuntimeError("The clean builder could not reproduce these variants")
            await engine.remove(reference)
            # Nothing ever opens an input connection to the captured machine.
            vm = await slipstream.boot(engine, library=True, effects=effects)
            opening = await engine.screen(vm)
            if slipstream.library_serial(opening) or opening != first:
                raise RuntimeError("Preparing shaders changed the opening frame")
            name, _ = await engine.capture(vm)
            # Its renderer finishes writing the driver's files when it exits.
            await engine.remove(vm)
            return await asyncio.to_thread(
                self.save,
                fill,
                name,
                hashlib.sha256(opening).hexdigest(),
                effects,
                expected,
                pictures,
            )

    async def rehearse(self, path, expected):
        """Two forks on separate networks must start clean and draw without compiling."""
        point = self.open(path, expected)
        async with flight_worker(flight_cache.RENDERER, point=point) as home:
            async with slipstream.library_engine(home) as first, slipstream.library_engine(home) as second:
                await first.check_room(2)
                forks = []
                for engine in (first, second):
                    vm = engine.reserve("s")
                    await point.clone(engine, vm)
                    forks.append((engine, vm))
                draws = [await e.script(vm, "head -c 32 /dev/urandom | sha256sum") for e, vm in forks]
                if draws[0] == draws[1]:
                    raise RuntimeError("Two forks shared their random state")
                for engine, vm in forks:
                    drawn, found = await self.pictures(engine, vm, point.effects)
                    if drawn != point.pictures or found:
                        raise RuntimeError("A fork did not restore every shared shader")


STORE = FlightStore(slipstream.GAME / "community")


def main(store=STORE):
    parser = argparse.ArgumentParser(description="Manage the shared shader starts of one game")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--status", action="store_true")
    action.add_argument("--build", action="store_true", help="Prepare the waiting variants on an idle host")
    action.add_argument("--rollback", action="store_true", help="Return to the previous generation")
    action.add_argument("--clear", action="store_true", help="Delete all shared starts and hints")
    args = parser.parse_args()
    os.umask(0o077)
    if args.build:
        from tools.launcher.vm_demo import check_idle

        check_idle()
        print(
            json.dumps(asyncio.run(store.build()) or {"generation": None, "message": "Nothing to prepare"})
        )
    elif args.rollback:
        old, new = store.rollback()
        print(f"Blocked {old}. New games use {new or 'an ordinary start'}.")
    elif args.clear:
        store.clear()
    else:
        print(json.dumps(store.status(), indent=2))


if __name__ == "__main__":
    main()
