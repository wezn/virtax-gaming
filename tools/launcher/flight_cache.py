"""One optional, local Slipstream start point, created before opening the input socket."""

import asyncio
import hashlib
import os
import re
import shlex
import subprocess
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path

from serve.runtimes import WORKER_FILES
from serve.storage import atomic_json, directory, locked_dir, private, regular
from serve.virtax import HOME, IMAGE, boot_spec
from tools import slipstream
from tools.launcher.library import read
from tools.launcher.range_cache import features, ticket
from tools.launcher.worker import flight_worker, image_cache
from tools.stage import STAGE

ROOT = slipstream.GAME / "clean-start"
RENDERER = slipstream.GAME / "virgl/virtax-virgl"
VMM = slipstream.GAME.parent / "slipstream-checkpoint/virtax-vmm"
FILES = ("config.json", "boot.ext4", "ram.raw", "state.bin", "gpu.bin", "virgl.bin")
POINT = re.compile(r"(ptm-[0-9a-f]{10})-p[0-9a-f]{6}")


def stamp(path):
    info = path.stat()
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def recipe():
    config = image_cache(HOME, IMAGE)
    return {
        "version": 1,
        "boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "driver": Path("/proc/driver/nvidia/version").read_text(),
        "guest": boot_spec(None, ("--library",)),
        "memory": slipstream.LIBRARY_MEMORY,
        "runtime": slipstream.LIBRARY_RUNTIME,
        "files": [
            stamp(path)
            for path in (
                config,
                config.parent / "base.ext4",
                STAGE / "manifest.json",
                STAGE / "guest.tar",
                *(HOME / path for path in WORKER_FILES),
                slipstream.GAME / "game-1080",
                slipstream.GAME / "flight.frag",
                RENDERER,
                RENDERER.with_name("libvirglrenderer.so.1"),
            )
        ],
    }


def validate(folder, name, arguments=("--library",)):
    """Only the native, offline, single-disk format produced by this builder."""
    match = POINT.fullmatch(name)
    spec = boot_spec(None, arguments)
    if not match or not all(regular(folder / f) and (folder / f).stat().st_size for f in FILES):
        raise ValueError("Invalid Slipstream checkpoint")
    data = read(folder / "config.json")
    machine, disk = data["machine"], data["disk"]
    if not (
        data["format"] == 4
        and data["name"] == name
        and data["vgpu_memory_mib"] == 256
        and not data["data"]
        and not machine["data"]
        and re.fullmatch(match[1] + "-s[0-9a-f]{6}", machine["name"])
        and machine["name"] == machine["disk"] == disk["name"]
        and machine["network"] == match[1]
        and machine["command"] == spec["command"]
        and machine["cpus"] == spec["cpus"]
        and machine["memory_mib"] == slipstream.LIBRARY_MEMORY
        and (folder / "ram.raw").stat().st_size == slipstream.LIBRARY_MEMORY << 20
        and disk["image"]["reference"] == IMAGE
        and disk["size_mib"] == spec["disk_mib"]
        and (folder / "boot.ext4").stat().st_size == spec["disk_mib"] << 20
    ):
        raise ValueError("Unexpected Slipstream guest configuration")


def copy(source, dest, mode, *, files=FILES):
    subprocess.run(
        ["/usr/bin/cp", "--sparse=always", "--reflink=auto", "--", *(source / f for f in files), dest],
        stdin=subprocess.DEVNULL,
        timeout=60,
        check=True,
    )
    for name in files:
        (dest / name).chmod(mode)


@dataclass(frozen=True)
class Checkpoint:
    name: str
    opening: str
    # The VMM choice belongs to the player, not the identity of the clean start.
    vmm: Path | None = field(default=None, compare=False)

    def stage(self, home):
        # Every player owns a separate RAM file and graphics state. Only the
        # read-only boot image may be mapped by more than one VMM.
        private(ROOT)
        with locked_dir(ROOT, shared=True):
            if inspect() != self:
                raise ValueError("Slipstream start point changed")
            dest = home / "points" / self.name
            dest.mkdir(mode=0o700, parents=True)
            if self.vmm is None:
                copy(ROOT, dest, 0o600)
                return
            wrapper = home / "bin/virtax-vmm"
            if not wrapper.is_symlink():
                raise RuntimeError("Expected the private worker's VMM symlink")
            image = ROOT / "boot.ext4"
            # The worker clones this one-sector identity into the player disk.
            # The VMM verifies the opened image before mapping it privately.
            with (dest / "boot.ext4").open("xb") as disk:
                os.fchmod(disk.fileno(), 0o600)
                disk.write(ticket(image))
            copy(ROOT, dest, 0o600, files=[f for f in FILES if f != "boot.ext4"])
            command = shlex.join([str(self.vmm), "--virgl-checkpoint-base", str(image)])
            wrapper.unlink()
            with wrapper.open("x") as script:
                script.write(f'#!/bin/sh\nexec {command} "$@"\n')
            wrapper.chmod(0o700)

    async def clone(self, engine, vm):
        # This is the one point in the newly created worker. Its name
        # belongs to the builder, never add it to a live room's manifest.
        await engine.api(
            f"points/{self.name}/clone",
            {"name": vm, "network": engine.prefix, "network_serial": engine.net_serial},
        )
        frame = await engine.screen(vm)
        if hashlib.sha256(frame).hexdigest() != self.opening:
            raise RuntimeError("Slipstream did not restore its clean opening frame")
        return frame

    def invalidate(self):
        try:
            private(ROOT)
            with locked_dir(ROOT):
                if inspect() == self:
                    (ROOT / "ready.json").unlink()
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            pass


def private_boot_available():
    try:
        return regular(VMM) and b"--virgl-checkpoint-base " in features(VMM)
    except OSError:
        return False


def restore_options(point):
    """Keep the normal private copy available if the optional VMM cannot restore."""
    if isinstance(point, Checkpoint) and private_boot_available():
        return (replace(point, vmm=VMM), point)
    return (point,)


def inspect():
    marker = ROOT / "ready.json"
    if not regular(marker) or marker.stat().st_size > 65536:
        return None
    saved = read(marker)
    if (
        saved["recipe"] != recipe()
        or not re.fullmatch("[0-9a-f]{64}", saved["opening"])
        or any((ROOT / f).lstat().st_mode & 0o777 != 0o400 for f in FILES)
        or saved["files"] != [stamp(ROOT / f) for f in FILES]
    ):
        return None
    validate(ROOT, saved["name"])
    return Checkpoint(saved["name"], saved["opening"])


def current():
    try:
        private(ROOT)
        with locked_dir(ROOT, shared=True):
            return inspect()
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return None


def publish(source, name, opening, expected):
    validate(source, name)
    directory(ROOT)
    with locked_dir(ROOT), tempfile.TemporaryDirectory(dir=ROOT) as temp:
        copy(source, Path(temp), 0o400)
        if recipe() != expected:
            raise RuntimeError("Game or host changed during Slipstream preparation")
        marker = ROOT / "ready.json"
        marker.unlink(missing_ok=True)
        for path in FILES:
            os.replace(Path(temp) / path, ROOT / path)
        atomic_json(
            marker,
            {
                "name": name,
                "opening": hashlib.sha256(opening).hexdigest(),
                "recipe": expected,
                "files": [stamp(ROOT / f) for f in FILES],
            },
        )


async def build():
    """Called only by the host's --prepare command. No game or point argument."""
    expected = recipe()
    async with flight_worker(RENDERER) as home, slipstream.library_engine(home) as engine:
        await engine.check_room(1, captures=1)
        vm = await slipstream.boot(engine, library=True)
        opening = await engine.screen(vm)
        if (
            len(opening) != slipstream.LIBRARY_PICTURE
            or not opening.startswith(slipstream.LIBRARY_HEADER)
            or slipstream.library_serial(opening)
        ):
            raise RuntimeError("Expected the unplayed Slipstream start screen")
        name, _ = await engine.capture(vm)
        await asyncio.to_thread(publish, home / "points" / name, name, opening, expected)
    point = current()
    if not point:
        raise RuntimeError("Slipstream checkpoint did not validate")
    try:
        async with (
            flight_worker(RENDERER, point=point) as home,
            slipstream.library_engine(home) as engine,
        ):
            await engine.check_room(1)
            await point.clone(engine, engine.reserve("s"))
    except Exception:
        point.invalidate()
        raise
