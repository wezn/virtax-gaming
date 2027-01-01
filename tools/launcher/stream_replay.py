"""Play prerecorded game video through the real library, service and browser player.

No VM, desktop, personal session or live encoder is involved. The recorded
clips replace only the guest and NVENC. Everything which reacts to a network,
from the frame window to the browser's decoder, is the normal player code.
Encoder start time and per-frame delay are fixed estimates from VM runs.
"""

import argparse
import asyncio
import hashlib
import json
import math
import secrets
import socket
import struct
import tempfile
import time
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from aiohttp import web
from playwright.async_api import async_playwright

from tools import gamecast, slipstream
from tools.launcher import avc, server, vm_service
from tools.launcher.flight_vm import HUD, KEYS
from tools.launcher.library import ROOT, Library, write
from tools.launcher.live_video import LiveVideo
from tools.launcher.quality import AV1, AV1_DEEP, SMALL, STREAMS, scaled_rate
from tools.launcher.standby import Game, Standby
from tools.launcher.vm_sustain import LINKS, summary, trial
from tools.viewer_link import simulated_link

CLIPS = ROOT / ".build/replay-clips"
SECONDS = 6
RECORDED = {}
STARTUP = 0.34
SHUTDOWN = 0.12
ENCODE = 0.006


async def record_all(codec, height, top, quality):
    """Record every mode a run can reach first. Never encode or read files during play."""
    size = height * 16 // 9, height
    modes = [(fps, rate, None) for fps, tiers in STREAMS[height].items() for rate in tiers.values()]
    for small in (h for h in SMALL if h < height):
        modes += [(60, SMALL[small], small), (30, SMALL[small], small)]
        if small in STREAMS:
            modes += [(hz, STREAMS[small][hz]["economy"], small) for hz in (90, 120)]
    limit = STREAMS[height][top][quality]
    for fps, rate, small in modes:
        if fps <= top and rate <= limit:
            await clip(codec, fps, rate, size, small)


async def clip(codec, fps, bitrate, size, height):
    """Encode a panning game picture once with the same encoder settings as play."""
    # Encoders receive the plain codec name and record_all the browser's profile.
    key = codec if codec in AV1 else "h264", fps, bitrate, size, height
    if key not in RECORDED:
        RECORDED[key] = await load(*key)
    return RECORDED[key]


def encoding(codec, fps, bitrate, size, height):
    if codec not in AV1:
        return avc.encoder_args(fps, size, bitrate, pixel_format="yuv420p", height=height)
    return gamecast.av1(
        fps, "yuv420p", size=size, bitrate=bitrate, height=height, fast=fps > 60, deep=codec == AV1_DEEP
    )


async def load(codec, fps, bitrate, size, height):
    CLIPS.mkdir(mode=0o700, exist_ok=True)
    args = encoding(codec, fps, bitrate, size, height)
    # A clip from different encoder settings would measure an older player.
    settings = hashlib.sha256(" ".join(args).encode()).hexdigest()[:10]
    path = CLIPS / f"{codec}-{size[1]}-{height}-{fps}-{bitrate}-{settings}.bin"
    if not path.exists():
        width, tall = size
        pan = (
            f"scale={width * 3 // 2}:{tall * 3 // 2},"
            f"crop={width}:{tall}:x='(iw-ow)*(.5+.5*sin(t*2*PI/3))':y='(ih-oh)*(.5+.5*sin(t*2*PI/6))',"
            "noise=alls=9:allf=t,format=yuv420p"
        )
        picture = ROOT / "examples/launcher/slipstream.png"
        source = ["ffmpeg", "-nostdin", "-loglevel", "error", "-loop", "1", "-framerate", str(fps)]
        source += ["-t", str(SECONDS), "-i", str(picture), "-vf"]
        if "-s:v" in args:
            i = args.index("-s:v")
            pan += ",scale=" + args[i + 1].replace("x", ":")
            del args[i : i + 2]
        async with slipstream.process(*source, pan, *args) as proc:
            parser = gamecast.ivf_frames if codec in AV1 else avc.access_units
            frames = []
            try:
                async for frame in parser(proc.stdout):
                    frames.append(frame)
            except (asyncio.IncompleteReadError, ValueError):
                pass  # End of this finite recording.
        # Only the first frame is a keyframe, so a clip always repeats from there.
        if len(frames) < fps * 2:
            raise RuntimeError("Could not record a replay clip")
        path.write_bytes(b"".join(struct.pack("<I", len(f)) + f for f in frames))
    data = path.read_bytes()
    frames, at = [], 0
    while at < len(data):
        (length,) = struct.unpack_from("<I", data, at)
        frames.append(data[at + 4 : at + 4 + length])
        at += 4 + length
    return frames


class Controls:
    def __init__(self):
        self.ack = self.mask = 0
        self.held = set()

    def event(self, data):
        match data:
            case ["key", str(code), bool(down), *extra] if code in KEYS:
                (self.held.add if down else self.held.discard)(code)
                if extra:
                    self.ack = extra[0]
            case ["release"]:
                self.held.clear()
        self.mask = 0
        for code in self.held:
            self.mask |= KEYS[code]

    def close(self):
        self.held.clear()


class ReplayVideo:
    def __init__(self, size):
        self.size = size
        self.key = None
        self.used = False

    async def close(self):
        # A used FFmpeg and NVENC session takes a while to exit.
        if self.used:
            await asyncio.sleep(SHUTDOWN)
        self.used = False
        self.key = None

    def detach(self):
        pass

    async def prepare(self, *, fps, codec, quality, scaled=None):
        bitrate = scaled_rate(scaled, fps) if scaled else STREAMS[self.size[1]][fps][quality]
        self.frames_ready = await clip(codec, fps, bitrate, self.size, scaled)
        await asyncio.sleep(STARTUP)
        self.key = fps, bitrate, scaled

    async def packets(self, controls, frames, fps):
        # Like the monitor capture, take the latest game state at a tick and
        # never queue an old picture while the sender waits for receipts.
        clock = asyncio.get_running_loop().time
        tick = math.floor(clock() * fps) + 1
        i = 0
        while True:
            await asyncio.sleep(tick / fps - clock())
            state = HUD.pack(controls.ack, 0, int(time.monotonic() * 1000) & 0xFFFFFFFF, 0, 0,
                             64 | controls.mask & 31, 0)  # fmt: skip
            await asyncio.sleep(ENCODE)
            yield state + frames[i % len(frames)]
            i += 1
            tick = max(tick + 1, math.floor(clock() * fps) + 1)

    async def send(self, controls, codec, ws, fps, pending, size, *, bitrate, height=None):
        frames = await clip(codec, fps, bitrate, self.size, height)
        if self.key != (fps, bitrate, height):
            await asyncio.sleep(STARTUP)
        self.key = None
        self.used = True
        await gamecast.send_frames(ws, fps, pending, self.packets(controls, frames, fps), kind=8)


class ReplayMachine:
    def __init__(self, size):
        self.details = {"graphics": "Recorded clips", "start": "Replay", "memoryMiB": 0, "cpus": 0}
        self.size = size
        self.video = ReplayVideo(size)

    async def nothing(self):
        pass

    open = prepare = create = pause = resume = discard = close = nothing

    async def prime(self, **settings):
        await self.video.prepare(**settings)

    prepare_resume = prime

    async def running(self):
        return True

    async def usage(self):
        raise RuntimeError("No guest")

    async def sound(self, ws, pending):
        # 10 ms of a quiet tone. The level never counts as digital silence.
        tone = b"".join(
            struct.pack("<hh", *(2 * (round(900 * math.sin(i * math.pi / 24)),))) for i in range(480)
        )
        clock = asyncio.get_running_loop().time
        due = clock()
        while True:
            due += 0.01
            await asyncio.sleep(due - clock())
            # Same rule as gamecast.send_pcm. The previous player has no such check.
            if not getattr(pending, "starved", bool)():
                await ws.send_bytes(b"\x02\0" + tone)

    async def stream(self, ws, *, fps, codec, quality, on_tune=None, on_usage=None, on_detach=None):
        controls = Controls()
        pending = gamecast.FrameWindow()
        live = LiveVideo(
            self.video,
            (controls,),
            lambda: ReplayVideo(self.size),
            ReplayVideo.prepare,
            codec,
        )
        await gamecast.stream(
            controls,
            gamecast.receive(ws, controls, pending, on_usage=on_usage),
            self.sound(ws, pending),
            live.capture(ws, fps, pending, self.size, quality=quality, on_tune=on_tune),
            on_detach=on_detach,
        )


class NoDesktop:
    """Never look at, start or stop the personal desktop."""

    def __init__(self):
        self.lock = asyncio.Lock()

    def current(self):
        return None


class Replay(Standby):
    """The normal client for a service which this process owns."""

    def __init__(self, folder, height):
        super().__init__("replay", game="slipstream")
        self.spec = Game("Replay", height)
        self.directory = folder
        self.socket = folder / "game.sock"
        self.service = self.task = None

    async def enable(self, *, fps=60, codec="av1", quality="balanced", keep=True):
        settings = server.options(
            {"fps": str(fps), "codec": codec, "quality": quality}, self.spec.height, 60, virtual=True
        )
        size = self.spec.height * 16 // 9, self.spec.height
        self.service = vm_service.VMService(
            self.directory, secrets.token_hex(8), ReplayMachine(size), game=self.game, spec=self.spec,
            keep=True, settings=settings,
        )  # fmt: skip
        self.task = asyncio.create_task(self.service.run())

    async def finish(self):
        if self.service:
            self.service.stop()
            await self.task


@asynccontextmanager
async def replay(height, link):
    with tempfile.TemporaryDirectory(prefix="stream-replay-") as folder, socket.socket() as sock:
        path = Path(folder)
        catalog = Library(path / "library.json", path / "shelf.json")
        write(catalog.config, {"apps": [], "virtax_slipstream": True})
        unit = Replay(path, height)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        token = secrets.token_urlsafe(32)
        app = server.application(port, token, library=catalog, sessions=NoDesktop(), standby=[unit])
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=4)
        await runner.setup()
        try:
            await web.SockSite(runner, sock).start()
            async with async_playwright() as playwright, AsyncExitStack() as services:
                args = ["--autoplay-policy=no-user-gesture-required"]
                if link:
                    proxy = await services.enter_async_context(simulated_link(port, profile=link))
                    args.append(f"--host-resolver-rules=MAP 127.0.0.1:{port} 127.0.0.1:{proxy}")
                browser = await playwright.chromium.launch(args=args)
                try:
                    yield browser, f"http://127.0.0.1:{port}/#{token}", unit
                finally:
                    await browser.close()
        finally:
            await runner.cleanup()
            await unit.finish()


def with_sound(source):
    """Give Slipstream's player the sound of a normal game."""
    for old, new, count in (
        ("if (!flying) sound.", "sound.", 2),
        ("['key','release',", "['key','release','audio',", 1),
        ("if (options.virtual && app === 'slipstream') sound.close()\n  else sound", "sound", 1),
    ):
        if source.count(old) != count:
            raise RuntimeError("The player's sound conditions changed. Update stream_replay")
        source = source.replace(old, new)
    return source


async def audible(page):
    """Use both Slipstream's frame telemetry and a normal game's sound."""

    async def player(route):
        source = with_sound((server.WEB / "player.js").read_text())
        await route.fulfill(body=source, content_type="text/javascript")

    await page.route("**/player.js", player)


async def run(args):
    report = {
        "height": args.height,
        "fps": args.fps,
        "quality": args.quality,
        "label": args.label,
        "links": {},
    }
    codec = "h264-52" if args.h264 else AV1_DEEP
    await record_all(codec, args.height, args.fps, args.quality)
    for i in range(args.runs):
        for name in args.links:
            link = LINKS[name]()
            async with replay(args.height, link) as (browser, url, unit):
                data, stats = await trial(browser, url, unit, link, args, setup=audible)
            if not data["sound"]:
                raise RuntimeError("The player never scheduled any sound")
            result = {**summary(data, args.fps), "stats": stats}
            report["links"].setdefault(name, []).append(result)
            print(name, i + 1, json.dumps(result), flush=True)
            if args.out:
                args.out.write_text(json.dumps(report, indent=2) + "\n")
            if args.raw:
                args.raw.mkdir(exist_ok=True)
                (args.raw / f"{args.label}-{name}-{i + 1}.json").write_text(json.dumps(data))
    return report


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--height", type=int, choices=[720, 1080], default=1080)
    parser.add_argument("--links", nargs="+", choices=LINKS, default=list(LINKS))
    parser.add_argument("--fps", type=int, choices=[30, 60, 90, 120], default=120)
    parser.add_argument("--quality", choices=["economy", "balanced", "high", "ultra"], default="balanced")
    parser.add_argument("--seconds", type=float, default=45)
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--h264", action="store_true")
    parser.add_argument("--label", default="replay")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--raw", type=Path)
    return parser.parse_args(argv)


if __name__ == "__main__":
    asyncio.run(run(arguments()))
