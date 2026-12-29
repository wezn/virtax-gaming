"""Explicit Linux software preview for contributors without a Virtax GPU worker.

Each player gets a real native process. We reconstruct its input prefix on
restore. This only works for this deterministic game and proves nothing
about a hypervisor. Production and measurement commands use Virtax.
"""

import asyncio
import json
import os
import secrets
import shutil
import tempfile
import time
from pathlib import Path

from .bundle import variant_args
from .game import ASSETS, BUILD, Game, Point, milliseconds
from .retirement import Retirements


class Preview:
    label = "Software replay"
    hardware = False

    def __init__(self, *, fast=False, bundle=None):
        self.bundle = bundle
        self.fast = fast
        self.machines = {}
        self.points = set()
        self.retired = Retirements(self)

    async def __aenter__(self):
        self.scratch = tempfile.TemporaryDirectory(prefix="ptm-")
        self.root = Path(self.scratch.name)
        return self

    async def __aexit__(self, *_):
        for name in list(self.machines):
            await self.remove(name)
        self.points.clear()
        self.scratch.cleanup()

    async def start(self, *, variant=None):
        return await self._spawn(None, variant)

    async def restore(self, point: Point):
        if point.name not in self.points:
            raise ValueError("Missing replay")
        variant = point.state.get("variant") if self.bundle and self.bundle.replay else None
        return await self._spawn(point, variant)

    async def _spawn(self, point, variant):
        self.retired.check()
        extra = variant_args(self.bundle, variant)
        t = time.monotonic()
        name = "sw-" + secrets.token_hex(4)
        folder = self.root / name
        folder.mkdir()
        root, files = (self.bundle.root, self.bundle.files) if self.bundle else (BUILD, ASSETS)
        for asset in files:
            (folder / asset).symlink_to(root / asset)
        env = dict(os.environ, LP_NUM_THREADS="2")
        env.setdefault("EGL_LOG_LEVEL", "fatal")
        env["QUAY_REPLAY"] = str(len(point.commands) if point else 0)
        if self.fast:
            env["QUAY_FAST"] = "1"
        self.machines[name] = await asyncio.create_subprocess_exec(
            "./game" if self.bundle else "./quay", "--software", *extra, cwd=folder, env=env
        )
        try:
            await self.wait(name, 0)
            game = Game(self, name)
            if point:
                for op, val in point.commands:
                    await game.act(op, val, stream=False)
            await game.initialize(point)
            game.ready_ms = milliseconds(t)
            return game
        except BaseException:
            await self.retired.abandon(name)
            raise

    async def wait(self, name, seq):
        reply = self.root / name / "reply"
        async with asyncio.timeout(30):
            while True:
                if self.machines[name].returncode is not None:
                    raise RuntimeError("Neon Quay exited. Check the Mesa installation.")
                if reply.exists():
                    state = json.loads(reply.read_text())
                    if state["seq"] == seq:
                        return state
                await asyncio.sleep(0.008)

    async def input(self, name, seq, op, power):
        root = self.root / name
        if op == "patch":
            shutil.copy2(BUILD / "gate.so", root / "gate.so")
        (root / "tmp").write_text(f"{seq} {op} {power}\n")
        (root / "tmp").replace(root / "request")
        return await self.wait(name, seq)

    async def screen(self, name):
        return await asyncio.to_thread((self.root / name / "screen.ppm").read_bytes)

    async def capture(self, _):
        self.retired.check()
        name = "recipe-" + secrets.token_hex(4)
        self.points.add(name)
        return name, {}

    async def discard(self, point):
        self.points.discard(point if isinstance(point, str) else point.name)

    async def remove(self, name):
        proc = self.machines.get(name)
        if not proc:
            return
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 4)
            except TimeoutError:
                proc.kill()
                await proc.wait()
        if (self.root / name).exists():
            shutil.rmtree(self.root / name)
        del self.machines[name]
