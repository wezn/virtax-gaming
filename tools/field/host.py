"""One private test tenant per invocation. Its only control channel is a pipe."""

import argparse
import asyncio
import json
import logging
import os
import secrets
import stat
import struct
import sys
import tempfile
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from unittest.mock import patch

from aiohttp import WSMsgType, web

from clients.native.fixtures import video
from clients.native.login import private_process
from clients.native.protocol import Mode
from clients.native.trial import bounded, finish, hardware, supervise
from clients.native.vm_benchmark import active, release_player
from tools.launcher import accounts_fixture, players, server, vm_demo
from tools.launcher.accounts import Accounts
from tools.launcher.capacity_host import Refused
from tools.launcher.library import write
from tools.launcher.quality import STREAMS
from tools.launcher.standby import GAMES
from tools.stage import CHECKOUT, PIN, ROOT

from . import stages
from .device import revision
from .timing import Invalid

HOLD_MS = 50
SERVICE = "tools.launcher.vm_service"
DIAGNOSTIC = "tools.field.service"


def now():
    return time.monotonic_ns() / 1e6


class ObservedSocket:
    """Observe the two directions at the outermost authenticated WebSocket."""

    def __init__(self, ws, trace):
        self.ws = ws
        self.trace = trace

    def __getattr__(self, name):
        return getattr(self.ws, name)

    async def __aiter__(self):
        async for message in self.ws:
            at = now()
            if message.type == WSMsgType.TEXT and message.data.startswith('["key","Space",'):
                match message.json():
                    case ["key", "Space", bool(down), *extra]:
                        self.trace["edges"].append(
                            {"at": at, "down": down, "sequence": extra[0] if extra else 0}
                        )
            yield message

    async def send_bytes(self, data):
        if data[0] in (1, 8):
            seq = struct.unpack_from("<I", data, 1)[0]
            if seq == 1:
                self.trace["generations"] += 1
            self.trace["frames"].append(
                {
                    "generation": self.trace["generations"],
                    "id": seq,
                    "sent": now(),
                    "bytes": len(data) - (21 if data[0] == 8 else 5),
                }
            )
        elif data[0] in (5, 7, 10, 11):
            self.trace["changes"] += 1
        await self.ws.send_bytes(data)


async def synthetic(ws, mode, flight, cards):
    """Ack immediately. The simulated game deliberately responds 50 ms later."""
    lit = False
    ack = 0

    async def pictures():
        seq = 0
        due = time.monotonic()
        while not ws.closed:
            seq += 1
            header = struct.pack("<BI", 8 if flight else 1, seq)
            if flight:
                header += struct.pack("<IIIBBBB", ack, 0, seq, 0, 0, 64 | (16 * lit), 0)
            await ws.send_bytes(header + cards[int(lit)])
            due += 1 / mode.fps
            await asyncio.sleep(max(0, due - time.monotonic()))

    sender = asyncio.create_task(pictures())
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            match msg.json():
                case ["key", "Space", bool(pressed), *extra]:
                    ack = extra[0] if flight else 0
                    await asyncio.sleep(HOLD_MS / 1000)
                    lit = pressed
                case ["key", "KeyR", True]:
                    lit = False
                case ["button", 0, True]:
                    await asyncio.sleep(HOLD_MS / 1000)
                    lit = True
                    await asyncio.sleep(HOLD_MS / 1000)
                    await ws.send_bytes(
                        b"\x02\0" + bytes(960) + struct.pack("<hh", 8192, 8192) + bytes(956)
                    )
    finally:
        sender.cancel()
        with suppress(asyncio.CancelledError, ConnectionError):
            await sender


class DiagnosticPlayer(players.PlayerStandby):
    """Start the traced service in the same restricted unit as an ordinary game."""

    credits = None

    async def enable(self, **kwargs):
        original = asyncio.create_subprocess_exec
        redirected = 0

        async def launch(*args, **options):
            nonlocal redirected
            if args[0] == "systemd-run":
                if args.count(SERVICE) != 1:
                    raise Invalid("unexpected game service")
                args = [DIAGNOSTIC if arg == SERVICE else arg for arg in args]
                if self.credits:
                    args.insert(1, f"--setenv={stages.CREDITS}={self.credits}")
                redirected += 1
            return await original(*args, **options)

        with patch.object(asyncio, "create_subprocess_exec", launch):
            await super().enable(**kwargs)
        if redirected != 1:
            raise Invalid("game service was not traced")


@asynccontextmanager
async def tenant(game, simulated, diagnostic=False, credits=None):
    """Grant one built-in game to a new local test identity. No owner library."""
    with tempfile.TemporaryDirectory(prefix="vxf", dir="/tmp") as tmp:
        root = Path(tmp)
        db = Accounts(root / "accounts.sqlite3", players=root / "players")
        user = db.sign_in("test.invalid", "test", invite=db.invite([game], name="Field"))
        config = root / "library.json"
        write(config, {"computer": "Test", "apps": [], "virtax_" + game: True})
        rooms = {}
        settings = players.Settings("", "", "")
        capacity = (
            players.Capacity(settings, count=lambda: [], owner=lambda: False)
            if simulated
            else players.Capacity(settings)
        )

        def standby(uid, key):
            if simulated:
                return accounts_fixture.LocalStandby(uid, key, capacity, root, b"", rooms)
            kind = DiagnosticPlayer if diagnostic else players.PlayerStandby
            vm = kind(uid, key, capacity, config=config)
            if credits:
                vm.credits = credits
            return vm

        app = players.Tenant(user, db.storage(user.id), capacity, config=config, standby=standby)
        (vm,) = app.machines
        if vm.game != game or vm.directory.is_symlink() or vm.directory.exists():
            app.socket.close()
            raise Invalid("expected a new test unit")
        nonce = secrets.token_hex(16)

        async def calibration(request):
            arrived = now()
            return web.json_response([nonce, arrived, now()])

        app.app.router.add_get("/field/time", calibration)
        try:
            await app.start()
            yield app, vm, nonce
        finally:
            try:
                await finish(app.stop())
            finally:
                if simulated:
                    for room, task in rooms.values():
                        room.stop()
                        await finish(asyncio.wait_for(task, 10))
                else:
                    await finish(release_player(vm, user.id))


async def run(job, cards, exchange):
    game = job["game"]
    mode = Mode(job["codec"], 1080, job["fps"], "balanced")
    trace = {"frames": [], "edges": [], "generations": 0, "connections": 0, "changes": 0, "matched": True}
    original = server.bridge

    async with tenant(game, cards is not None, job.get("stages", False), job.get("credits")) as (
        app,
        vm,
        nonce,
    ):

        async def bridge(ws, sid, settings, *, vm_socket):
            trace["connections"] += 1
            if vm_socket != vm.socket or settings != {
                "codec": mode.codec,
                "quality": mode.quality,
                "fps": mode.fps,
            }:
                trace["matched"] = False
                await ws.close()
                return
            stream = ObservedSocket(ws, trace)
            if cards is not None:
                trace["boot"] = "simulation"
                return await synthetic(stream, mode, game == "slipstream", cards)
            trace["boot"] = active(vm, {**job, "height": 1080})
            return await original(stream, sid, settings, vm_socket=vm_socket)

        async def turn():
            with patch.object(server, "bridge", bridge):
                await finish(vm.enable(codec=mode.codec, fps=mode.fps, quality=mode.quality, keep=False))
                await vm_demo.wait_for(vm, "ready", 210)
                async with asyncio.timeout(job["seconds"] + 75):
                    await exchange({"port": app.port, "token": app.token, "nonce": nonce})
                if job.get("stages") and trace["connections"] == 1 and not trace["changes"]:
                    path = vm.directory / "stages.json"
                    async with asyncio.timeout(8):
                        while True:
                            try:
                                samples = json.loads(await asyncio.to_thread(path.read_bytes))
                                break
                            except FileNotFoundError:
                                await asyncio.sleep(0.05)
                    trace["stages"] = stages.attach(trace["frames"], samples)

        if cards is not None:
            await turn()
        else:
            await supervise(vm, turn)
    return trace


async def serve(job, lock, wait, exchange):
    if (
        job["game"] not in GAMES
        or job["codec"] not in ("av1", "h264-52")
        or job["fps"] not in (60, 120)
        or type(job["seconds"]) is not int
        or not 2 <= job["seconds"] <= 600
        or type(job["simulate"]) is not bool
        or type(job.get("stages", False)) is not bool
        or (job.get("stages") and job["simulate"])
        or job.get("credits") not in (None, 1, 2)
        or (job.get("credits") and not (job.get("stages") and job["game"] == "range"))
    ):
        raise Invalid("invalid field request")
    meta = {
        "app": await asyncio.to_thread(revision, ROOT),
        "target_mbps": STREAMS[1080][job["fps"]]["balanced"],
        "simulation": job["simulate"],
    }
    if job["simulate"]:
        mode = Mode(job["codec"], 1080, job["fps"], "balanced")
        cards = [p[5:] for p in await video(mode, 2, card=True, mbps=meta["target_mbps"])]
        return {**meta, **await run(job, cards, exchange)}
    if lock is None or not 0 <= wait <= 900:
        raise Invalid("missing hardware lock")
    meta["worker"] = await asyncio.to_thread(revision, CHECKOUT)
    if meta["worker"] != PIN:
        raise Invalid("worker pin mismatch")
    async with hardware(lock, wait=wait) as counters:
        result = await run(job, None, exchange)
    return {**meta, **result, "idle": {k: counters[k] for k in ("gpu_pct", "cpu_pct", "load1")}}


def emit(data):
    print(json.dumps(data, allow_nan=False, separators=(",", ":")), flush=True)


async def connected(reader, job, lock, wait):
    """Cancel a queued or booting turn if its client goes away."""
    ready = False
    finished = asyncio.Event()

    async def exchange(private):
        nonlocal ready
        ready = True
        emit(private)
        await finished.wait()

    async def monitor():
        if await reader.readline() != b"done\n" or not ready:
            raise Invalid("client disconnected")
        finished.set()

    watcher = asyncio.create_task(monitor())
    work = asyncio.create_task(serve(job, lock, wait, exchange))
    try:
        done, _ = await asyncio.wait((watcher, work), return_when=asyncio.FIRST_COMPLETED)
        if watcher in done:
            watcher.result()
        return await work
    finally:
        for task in (watcher, work):
            if not task.done() and not task.cancelling():
                task.cancel()
        await asyncio.gather(watcher, work, return_exceptions=True)


async def main(args):
    reader = asyncio.StreamReader(limit=4096)
    await asyncio.get_running_loop().connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), sys.stdin
    )
    job = json.loads(await asyncio.wait_for(reader.readline(), 10))

    emit(await connected(reader, job, args.lock, args.wait))


if __name__ == "__main__":
    private_process()
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path)
    parser.add_argument("--wait", type=int, default=0)
    args = parser.parse_args()
    for stream in (sys.stdin, sys.stdout):
        mode = os.fstat(stream.fileno()).st_mode
        if not (stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)):
            parser.error("Launch from the field client over private pipes.")
    try:
        asyncio.run(bounded(main(args)))
    except (Exception, asyncio.CancelledError) as exc:
        with suppress(BrokenPipeError):
            emit({"error": "refused" if isinstance(exc, Refused) else "host"})
        raise SystemExit(1) from None
