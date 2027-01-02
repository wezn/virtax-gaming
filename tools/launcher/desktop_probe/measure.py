"""Browser measurement and disposable private desktop fixture."""

import argparse
import asyncio
import hashlib
import json
import math
import os
import secrets
import socket
import statistics
import struct
import subprocess
import time
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext, suppress
from itertools import pairwise
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import web
from playwright.async_api import async_playwright, expect

from tools import gamecast
from tools.launcher import capacity_host as host
from tools.launcher import desktop_video, server, vm_contention_test, vm_input
from tools.launcher.browser_test import Fixture
from tools.launcher.desktop_probe import host as lab
from tools.launcher.library import Library, write
from tools.launcher.quality import FAST_DESKTOP, RATES, desktop_rates, options
from tools.viewer_link import Link, simulated_link


def sampled_timing(log):
    """Time the latest decoded key state visible to each animation callback.

    More than one draw can land between callbacks. If a key change and its
    release were both drawn, only the second state could have been sampled.
    These times exclude compositor and display latency.
    """
    draws = {row[0]: row[5] for row in log["frames"]}
    inputs = log["inputs"]
    times, responses = [], []
    index = 0
    last = None
    previous = previous_draw = 0
    for draw, at in zip(log["raf"], log["sampledAt"], strict=True):
        if at < draw or draw not in draws or at < previous or draw < previous_draw:
            raise ValueError("Invalid animation sample")
        previous, previous_draw = at, draw
        if draws[draw] == last:
            continue
        last = draws[draw]
        times.append(at)
        press = None
        while index < len(inputs):
            sent, elapsed = inputs[index]
            # The elapsed value was obtained by subtracting two browser times.
            if sent + elapsed > draw + 1e-6:
                break
            press = sent
            index += 1
        if press is not None:
            responses.append(at - press)
    return {
        "raf_input_ms": vm_input.distribution(responses) if responses else None,
        "raf_inputs": len(responses),
        "raf_unsampled_inputs": len(inputs) - len(responses),
        "raf_fresh_gap_ms": vm_input.distribution([b - a for a, b in pairwise(times)])
        if len(times) > 1
        else None,
    }


def decoder_timing(log, seconds):
    """Separate WebCodecs delivery from player scheduling and the canvas call."""
    if "decoded" not in log:
        return {}  # Reports from before the decoder callback was instrumented.
    decode, waiting = [], []
    for row in log["frames"]:
        drawn, received, cost, output = row[0], row[2], row[7], row[8]
        if output is None or not received <= output <= drawn - cost + 1e-6:
            raise ValueError("Missing or out-of-order decoder output")
        decode.append(output - received)
        waiting.append(max(0, drawn - cost - output))
    return {
        "decoded_fps": round(log["decoded"] / seconds, 2),
        "packet_to_output_ms": vm_input.distribution(decode),
        "output_to_canvas_ms": vm_input.distribution(waiting),
    }


def sound_offsets(log):
    """Compare only an unambiguous change of the expected synthetic amplitude."""
    changes = [
        (b[0] + (b[1] - b[2]) * 1000, b[-1] > 0.16)
        for a, b in pairwise(log["sound"])
        if (a[-1] > 0.16) != (b[-1] > 0.16)
    ]
    # The test starts with a press and waits for the matching picture
    # before reversing the key. There is no following boundary for the
    # final press or release. A burst can contain a late and a new marker.
    offsets = []
    for i, ((at, ms), (next_at, _)) in enumerate(pairwise(log["inputs"])):
        matches = [(t, high) for t, high in changes if at <= t < next_at]
        if len(matches) == 1 and matches[0][1] == (i % 2 == 0):
            offsets.append(matches[0][0] - (at + ms))
    return offsets


def summary(log):
    rows = log["frames"]
    seconds = (log["end"] - log["start"]) / 1000
    if seconds <= 0 or len(rows) < 2 or any(r[5] is None for r in rows):
        raise ValueError("Insufficient frames or missing marker")
    ids = [r[5] for r in rows]
    if any(a > b for a, b in pairwise(ids)):
        raise ValueError("Out-of-order marker")
    gaps = [b[0] - a[0] for a, b in pairwise(rows)]
    fresh = [r[0] for i, r in enumerate(rows) if not i or r[5] != rows[i - 1][5]]
    if len(fresh) < 2:
        raise ValueError("No movement")
    drawn = {row[0]: row[5] for row in rows}
    sampled = set(log["raf"])
    requested = log["requested"]
    audio = log["sound"]
    sound_gaps = [max(0, b[1] - a[1] - a[3]) * 1000 for a, b in pairwise(audio)]
    sync = sound_offsets(log)

    offset = min(log["clock"])[1]
    start, end = log["start"] + offset, log["end"] + offset
    samples = [row for row in log["samples"] if start <= row["at"] < end]
    encoded = sum(start <= at < end for at, _, _ in log["encoded"])
    forwarded = sum(start <= at < end for at, _, _ in log["traffic"])
    renders = {int(k): at for k, at in log["renders"].items()}
    if any(k not in renders for k in ids):
        raise ValueError("Unmatched serial")
    times = [r[0] + offset - renders[r[5]] for r in rows]
    if min(times) < -min(log["clock"])[0]:
        raise ValueError("Draw precedes render")
    fields = ("gpu_pct", "encoder_pct", "decoder_pct", "cpu_pct", "watts", "gpu_c")
    costs = {
        key: round(statistics.mean(row[key] for row in samples), 2)
        for key in fields
        if samples and all(row.get(key) is not None for row in samples)
    }

    def hz(n):
        return round(n / seconds, 2)

    return {
        **(sampled_timing(log) if "sampledAt" in log else {}),
        **decoder_timing(log, seconds),
        "render_fps": hz(sum(start <= at < end for at in renders.values())),
        "encoded_fps": hz(encoded),
        "forwarded_fps": hz(forwarded),
        "packet_fps": hz(log["received"]),
        "host_mean": costs,
        "render_to_draw_ms": vm_input.distribution(times),
        "worst_render_to_draw_ms": round(max(times), 2),
        "draw_fps": hz(len(rows)),
        "distinct_fps": hz(len(fresh)),
        "raf_callbacks_fps": hz(log["callbacks"]),
        "raf_samples_fps": hz(len(sampled)),
        "raf_distinct_fps": hz(len({drawn[t] for t in log["raf"]})),
        "repeats": len(rows) - len(fresh),
        "skipped_renders": ids[-1] - ids[0] + 1 - len(fresh),
        "missed_slots": max(0, round(log["target"] * seconds) - len(fresh)),
        "requested_slots_lost": max(0, round(requested["fps"] * seconds) - len(fresh)),
        "at_requested_size": sum(row[4] == requested["height"] for row in rows),
        "native_distinct_fps": hz(len({row[5] for row in rows if row[4] == requested["height"]})),
        "raf_native_distinct_fps": hz(
            len({row[5] for row in rows if row[0] in sampled and row[4] == requested["height"]})
        ),
        "scaled_draws": sum(row[4] < requested["height"] for row in rows),
        "video_mbps": round(log["videoBytes"] * 8e-6 / seconds, 2),
        "audio_mbps": round(log["audioBytes"] * 8e-6 / seconds, 3),
        "gap_ms": vm_input.distribution(gaps),
        "worst_gap": round(max(gaps), 2),
        "worst_fresh_gap": round(max(b - a for a, b in pairwise(fresh)), 2),
        "fresh_gap_ms": vm_input.distribution([b - a for a, b in pairwise(fresh)]),
        "decode_draw_ms": vm_input.distribution([r[0] - r[2] for r in rows]),
        "canvas_ms": vm_input.distribution([r[7] for r in rows]),
        "input_ms": vm_input.distribution([ms for _, ms in log["inputs"]]) if log["inputs"] else None,
        "worst_input_ms": round(max(ms for _, ms in log["inputs"]), 2) if log["inputs"] else None,
        "inputs": len(log["inputs"]),
        "sound_matches": len(sync),
        "unmatched_sound_intervals": max(0, len(log["inputs"]) - 1) - len(sync),
        "worst_sound_gap_ms": round(max(sound_gaps, default=0), 2),
        "outstanding": log["missing"],
        "sound_gaps_ms": round(sum(sound_gaps), 2),
        "sound_buffers": len(audio),
        "scheduled_audio_minus_draw_ms": vm_input.distribution(sync) if sync else None,
        "sockets": log["sockets"],
        "modes": len(log["modes"]),
    }


class Desktop(Fixture):
    def __init__(self, folder, args):
        super().__init__()
        self.folder, self.args = folder, args
        self.size = args.height * 16 // 9, args.height
        self.down = False
        self.capture = []
        self.first = []
        self.clip = []
        self.encoded = []
        self.traffic = []
        self.software = False
        self.codecs = []
        self.connected = asyncio.Event()
        self.compositor = asyncio.Lock()

    async def start(self, key, height, fps, on_stop):
        await super().start(key, height, fps, on_stop)
        self.session["liveTune"] = True

    async def audio(self, ws):
        # Synthetic 10 ms PCM at two amplitudes. Measure the scheduled
        # change against the decoded key marker, excluding real speakers.
        tones = [
            b"\x02\0"
            + b"".join(
                struct.pack("<hh", *([int(amp * math.sin(i * math.pi / 24))] * 2)) for i in range(480)
            )
            for amp in (1700, 9000)
        ]
        next_at = time.monotonic()
        while True:
            await ws.send_bytes(tones[self.down])
            next_at += 0.01
            await asyncio.sleep(max(0, next_at - time.monotonic()))

    async def stream(self, request):
        settings = options(request.query, self.args.height, self.session["fps"], fast_desktop=True)
        self.streams.append(settings.copy())
        self.software = False
        self.connected.set()
        ws = self.viewer = web.WebSocketResponse(max_msg_size=512, compress=False)
        await ws.prepare(request)
        # Use the same flow control, encoder warmup and recovery as a real
        # desktop. The failure injection leaves the software path intact.
        failure = nullcontext()
        if self.args.cpu:
            failure = patch.object(
                desktop_video.DesktopVideo, "open", AsyncMock(side_effect=gamecast.EncoderUnavailable)
            )
        elif self.args.reject_fast:
            original = desktop_video.DesktopVideo.open

            async def limited(video, codec, fps, size, *args):
                if fps not in RATES[size[1]]:
                    raise gamecast.EncoderUnavailable
                return await original(video, codec, fps, size, *args)

            failure = patch.object(desktop_video.DesktopVideo, "open", limited)
        with suppress(ConnectionError, asyncio.IncompleteReadError), failure:
            await desktop_video.stream(ws, self.size, **settings)
        return ws

    @asynccontextmanager
    async def launch(self):
        desktop = self
        capture = gamecast.capture_args
        forward = server.forward
        send = gamecast.send_frames

        async def encoded(ws, fps, pending, frames, *args, **kwargs):
            # Count compressed pictures before the sender's flow-control
            # window. A mode change can retire one without forwarding it.
            async def packets():
                async for frame in frames:
                    self.encoded.append([time.monotonic() * 1000, fps, len(frame)])
                    yield frame

            await send(ws, fps, pending, packets(), *args, **kwargs)

        class Controls(gamecast.Controls):
            def event(self, data):
                super().event(data)
                if data[:2] == ["key", "Space"]:
                    desktop.down = data[2]
                elif data[0] == "point":
                    desktop.inputs.append(data[1:3])
                elif data == ["button", 0, False]:
                    desktop.clicked.set()

        async def layout(keyboard, key):
            # The fixture uses Xvfb's default US layout. Keep the gateway's
            # state in sync without invoking the live desktop layout helper.
            if key == "us":
                keyboard.layout = key

        def record(fps, size):
            args = capture(fps, size)
            self.capture.append([args[args.index("-video_size") + 1], fps])
            return args

        async def trace(source, target, audio, *, video=False, keyboard=None):
            if not video:
                return await forward(source, target, audio, keyboard=keyboard)

            async def messages():
                async for msg in source:
                    if isinstance(msg.data, bytes) and msg.data[:1] == b"\x05":
                        self.software = True
                    if isinstance(msg.data, bytes) and msg.data[:1] == b"\x01":
                        seq = int.from_bytes(msg.data[1:5], "little")
                        if seq == 1:
                            self.first.append(msg.data[5:])
                            codec = self.streams[-1]["codec"]
                            self.codecs.append("h264" if self.software else codec)
                        if self.args.clip and len(self.first) == 1 and len(self.clip) < 240:
                            self.clip.append(msg.data[5:])
                        self.traffic.append([time.monotonic() * 1000, seq, len(msg.data) - 5])
                    yield msg

            await forward(messages(), target, audio, video=True)

        folder = self.folder
        write(
            folder / "library.json",
            {"apps": [{"id": "probe", "name": "Desktop probe", "command": ["/bin/true"]}]},
        )
        lib = Library(folder / "library.json", folder / "state.json")
        token = secrets.token_urlsafe(32)
        async with AsyncExitStack() as stack:
            for mod, name, value in [
                (server, "PLAY", folder),
                (server.Keyboard, "apply", layout),
                (server, "forward", trace),
                (gamecast, "audio", self.audio),
                (gamecast, "send_frames", encoded),
                (gamecast, "Controls", Controls),
                (gamecast, "capture_args", record),
            ]:
                stack.enter_context(patch.object(mod, name, value))
            sock = stack.enter_context(socket.socket())
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            private = web.Application()
            private.router.add_get("/stream", self.stream)
            app = server.application(port, token, library=lib, sessions=self)
            for service in (private, app):
                runner = web.AppRunner(service, access_log=None, shutdown_timeout=3)
                await runner.setup()
                stack.push_async_callback(runner.cleanup)
                if service is app:
                    await web.SockSite(runner, sock).start()
                else:
                    await web.UnixSite(runner, folder / "0123456789abcdef.sock").start()
            yield port, f"http://127.0.0.1:{port}/#{token}"


def probe(packet, av1):
    if av1:
        packet = (
            struct.pack("<4sHH4sHHIIII", b"DKIF", 0, 32, b"AV01", 0, 0, 1, 1, 1, 0)
            + struct.pack("<IQ", len(packet), 0)
            + packet
        )
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-f",
            "ivf" if av1 else "h264",
            "-i",
            "pipe:0",
            "-show_entries",
            "stream=codec_name,width,height,profile,level,pix_fmt,color_range,color_space,color_transfer,color_primaries",
            "-of",
            "json",
        ],
        input=packet,
        capture_output=True,
        check=True,
        timeout=5,
    )
    return json.loads(proc.stdout)["streams"][0]


async def monitor(samples):
    previous = host.cpu()
    while True:
        await asyncio.sleep(0.75)
        status, previous = await asyncio.to_thread(lab.sample, previous)
        samples.append({"at": time.monotonic() * 1000, **status})


async def render_times(app, times):
    while line := await app.stdout.readline():
        key, stamp = line.split()
        times[int(key)] = float(stamp) * 1000
    raise RuntimeError("Scene stopped")


async def point(page, desktop):
    # Test that the game receives coordinates in desktop pixels at different
    # viewer sizes, even while the encoder produces a smaller picture.
    bounds = await page.locator("canvas").bounding_box()
    desktop.inputs.clear()
    desktop.clicked.clear()
    await page.mouse.click(bounds["x"] + bounds["width"] * 0.75, bounds["y"] + bounds["height"] * 0.25)
    async with asyncio.timeout(2):
        await desktop.clicked.wait()
    x, y = desktop.inputs[-1]
    w, h = desktop.size
    if abs(x - 0.75 * w) > 5 or abs(y - 0.25 * h) > 5:
        raise ValueError("Incorrect pointer mapping")
    return [x, y]


async def fullscreen(page, desktop):
    button = page.locator("#full")
    if desktop.args.simulate_hz:
        # Chromium can leave requestFullscreen pending if a manual
        # beginFrame is in flight. Dispatch between ticks, then allow the
        # next tick to complete the transition before inspecting layout.
        async with desktop.compositor:
            await button.press("Enter")
    else:
        await button.click()
    await expect(page.locator("#player:fullscreen")).to_be_visible()


def viewport(args):
    """Set the emulated screen in CSS pixels, independently of the stream size."""
    height = args.display_height or args.height
    return {"width": round((height * 16 // 9) / args.dpr), "height": round(height / args.dpr)}


async def exit_fullscreen(page, desktop):
    async with desktop.compositor:
        await page.evaluate("() => { document.exitFullscreen() }")
    await expect(page.locator("#player:fullscreen")).to_have_count(0)


async def controls(page, desktop):
    positions = [await point(page, desktop)]
    await exit_fullscreen(page, desktop)
    screen = viewport(desktop.args)
    # Changing the emulated surface during beginFrame can leave Chromium
    # waiting for the old surface forever. Serialize only the resize command.
    # The next tick must be free to complete the resulting layout.
    async with desktop.compositor:
        await page.set_viewport_size({"width": 1024, "height": 768})
    await expect(page.locator("canvas")).to_have_js_property("clientWidth", 1024)
    positions.append(await point(page, desktop))
    async with desktop.compositor:
        await page.set_viewport_size(screen)
    await fullscreen(page, desktop)
    await expect(page.locator("canvas")).to_have_js_property("clientWidth", screen["width"])
    return positions


async def change_rates(page, desktop, args):
    """Exercise a live round trip, then enter fast mode from an ordinary connection."""
    base = max(RATES[args.height])
    previous = desktop.current()
    viewer = desktop.viewer
    switches = []

    async def change(fps):
        await page.locator("#tune").click()
        await page.locator("[name=fps]").select_option(str(fps))
        await page.locator("#quality .accent").click()
        await expect(page.locator("#streamMode")).to_contain_text(
            f"{args.height}p · AV1 · {fps} fps target", timeout=8000
        )
        if previous is not desktop.current():
            raise ValueError("Changing capture rate replaced the desktop")
        switches.append([fps, len(desktop.streams)])

    for fps in (base, args.fps, base):
        await change(fps)
        if viewer is not desktop.viewer:
            raise ValueError("In-band rate change replaced the viewer")

    # Reconnect while at the ordinary rate. Entering fast mode now
    # requires a fresh codec probe and a new authenticated connection.
    desktop.connected.clear()
    await viewer.close(code=1013, message=b"Playback stalled")
    async with asyncio.timeout(10):
        await desktop.connected.wait()
    await expect(page.locator("#stats")).to_contain_text("Mbps", timeout=8000)
    if desktop.viewer is viewer or desktop.streams[-1].get("fast"):
        raise ValueError("Expected an ordinary connection")
    ordinary = desktop.viewer
    await change(args.fps)
    if desktop.viewer is ordinary or desktop.streams[-1].get("fast") != "1":
        raise ValueError("Expected a new fast connection")
    return switches


async def delay_bursts(page, link):
    """Hold both packets and their receipts without changing link capacity."""
    normal = link.delay_ms
    bursts = []
    for extra in (160, 245, 180):
        await asyncio.sleep(4)
        start = await page.evaluate("performance.now()")
        link.delay_ms = normal + extra
        try:
            await asyncio.sleep((extra + 50) / 1000)
        finally:
            link.delay_ms = normal
        bursts.append({"at": start, "extra_ms": extra, "end": await page.evaluate("performance.now()")})
    return bursts


async def dip(page, desktop, args):
    await asyncio.sleep(3)
    desktop.drop_at = await page.evaluate("performance.now()")
    args.link.mbps = args.dip
    restore = page.locator("#restore")
    deadline = time.monotonic() + 4
    await expect(restore).to_have_js_property("hidden", False, timeout=4000)
    desktop.reduced = await point(page, desktop)
    await asyncio.sleep(max(0, deadline - time.monotonic()))
    args.link.mbps = args.link_mbps
    desktop.recover_at = await page.evaluate("performance.now()")
    if args.auto_restore:
        return
    await page.mouse.move(2, 2)
    await page.locator("#metrics").click()
    await restore.click()
    await expect(restore).to_have_js_property("hidden", True)
    if await page.locator("#performance").is_visible():
        await page.locator(".metrics-title button").click()
    await expect(page.locator("#stats")).to_contain_text(f"{args.height}p", timeout=7000)


async def refresh(client, hz, compositor):
    """Drive headless Chromium at an emulated refresh rate. Skip missed ticks."""
    clock = asyncio.get_running_loop().time
    tick = clock()
    while True:
        async with compositor:
            await client.send("HeadlessExperimental.beginFrame", {"interval": 1000 / hz})
        tick += 1 / hz
        now = clock()
        if now > tick:
            tick += math.ceil((now - tick) * hz) / hz
        await asyncio.sleep(tick - now)


async def play(browser, url, desktop, args):
    screen = viewport(args)
    page = await browser.new_page(viewport=screen, screen=screen, device_scale_factor=args.dpr)
    page.set_default_timeout(9000)
    media = await page.context.new_cdp_session(page)
    async with asyncio.TaskGroup() as tasks:
        ticks = (
            tasks.create_task(refresh(media, args.simulate_hz, desktop.compositor))
            if args.simulate_hz
            else None
        )
        try:
            result = await observe(page, media, url, desktop, args)
        finally:
            if ticks:
                ticks.cancel()
    await page.close()
    return result


async def observe(page, media, url, desktop, args):
    height = args.height
    errors, decoders = [], []

    def properties(event):
        for prop in event["properties"]:
            if prop["name"] in ("kVideoDecoderName", "kIsPlatformVideoDecoder"):
                decoders.append([prop["name"], prop["value"]])

    media.on("Media.playerPropertiesChanged", properties)
    await media.send("Media.enable")
    page.on("pageerror", lambda err: errors.append(err.name))
    await page.add_init_script(path=lab.HERE / "measure.js")
    if args.codec != "auto":
        await page.add_init_script(
            """const support = VideoDecoder.isConfigSupported.bind(VideoDecoder)
        VideoDecoder.isConfigSupported = async c => c.codec."""
            + ("endsWith('.10')" if args.codec == "av1" else "startsWith('av01')")
            + " ? {supported:false} : support(c)"
        )
    try:
        await page.goto(url)
    except Exception:
        raise RuntimeError("Private test library did not open") from None
    await page.locator("#settings").click()
    for name, value in [("height", height), ("fps", args.fps), ("quality", args.quality)]:
        await page.locator(f"[name={name}]").select_option(str(value))
    await page.locator("#quality .accent").click()
    await page.locator(".game[data-id=probe] .card").click()
    await expect(page.locator("#stats")).to_contain_text("Mbps", timeout=12000)
    if args.exercise:
        await page.locator("#metrics").click()
        await page.locator("#pinStats input").check()
        await expect(page.locator("#liveStats")).to_be_visible()
    await fullscreen(page, desktop)
    positions = await controls(page, desktop) if args.exercise else []
    # The resize observer runs after layout and the backing store catches
    # up on the next picture. Sample after the final fullscreen transition.
    await page.wait_for_timeout(450)
    before = await vm_input.align(page)
    async with asyncio.TaskGroup() as tasks:
        if args.dip:
            tasks.create_task(dip(page, desktop, args))
        bursts = tasks.create_task(delay_bursts(page, args.link)) if args.delay_bursts else None
        result = await page.evaluate(
            "measureDesktop",
            {"height": height, "seconds": args.seconds, "interval": args.simulate_decode_ms},
        )
    after = await vm_input.align(page)
    if args.simulate_decode_ms and not result["delayed_outputs"]:
        raise ValueError("No full-size decoded pictures received the requested simulation")
    if args.reject_fast and (
        desktop.streams[0].get("fast") != "1"
        or not any(m["kind"] == 7 and m["fps"] == max(RATES[height]) for m in result["modes"])
        or any(m["kind"] == 5 for m in result["modes"])
    ):
        raise ValueError("Expected hardware fallback to an ordinary AV1 rate")
    target = 30 if args.cpu else desktop.streams[0]["fps"]
    result.update(
        requested={"height": height, "fps": args.fps, "quality": args.quality, "codec": args.codec},
        reject_fast=args.reject_fast,
        simulated_decode_ms=args.simulate_decode_ms,
        target=max(RATES[height]) if args.reject_fast else target,
        clock=[before, after],
        errors=errors,
        decoders=decoders,
        positions=positions,
        link_mbps=args.link_mbps,
        delay_ms=args.delay_ms,
        delay_bursts=bursts.result() if bursts else [],
        dip=args.dip,
        auto_restore=args.auto_restore,
        drop_at=getattr(desktop, "drop_at", None),
        recover_at=getattr(desktop, "recover_at", None),
        reduced=getattr(desktop, "reduced", None),
    )
    if args.exercise:
        await expect(page.locator("#liveStats")).to_be_visible()
        await expect(page.locator("#pinnedRate")).to_contain_text("Mbps")
        previous = desktop.current()
        desktop.connected.clear()
        await desktop.viewer.close(code=1013, message=b"Playback stalled")
        async with asyncio.timeout(10):
            await desktop.connected.wait()
        await expect(page.locator("#stats")).to_contain_text("Mbps")
        if not desktop.current() or previous is not desktop.current():
            raise ValueError("Reconnect replaced desktop")
        result["positions"].append(await point(page, desktop))
        await exit_fullscreen(page, desktop)
        if (
            desktop.streams[-1].get("fast")
            and not (args.cpu or args.reject_fast or args.link_mbps or args.load or args.clip)
            and not result["modes"]
        ):
            result["rate_switches"] = await change_rates(page, desktop, args)
    return result


@asynccontextmanager
async def scene(folder, height, hz):
    """Render a private desktop with a monotonic timestamp for every source serial."""
    samples, renders = [], {}
    async with AsyncExitStack() as stack:
        display = await stack.enter_async_context(lab.display(folder, height))
        app = await stack.enter_async_context(
            lab.process(
                folder / "scene",
                str(height),
                str(hz),
                display,
                cwd=folder,
                stdout=asyncio.subprocess.PIPE,
                env={
                    **os.environ,
                    "__EGL_VENDOR_LIBRARY_FILENAMES": "/usr/share/glvnd/egl_vendor.d/10_nvidia.json",
                },
            )
        )
        renderer = (await app.stdout.readline()).decode().strip()
        if not renderer:
            raise RuntimeError("No GPU render")
        tasks = await stack.enter_async_context(asyncio.TaskGroup())
        watch = tasks.create_task(monitor(samples))
        stamps = tasks.create_task(render_times(app, renders))
        try:
            yield renderer, samples, renders
        finally:
            watch.cancel()
            stamps.cancel()


async def measure(folder, args):
    desktop = Desktop(folder, args)
    hz = args.render_fps or (150 if args.fps == 120 else 90)
    async with AsyncExitStack() as stack:
        renderer, samples, renders = await stack.enter_async_context(scene(folder, args.height, hz))
        port, url = await stack.enter_async_context(desktop.launch())
        pw = await stack.enter_async_context(async_playwright())
        flags = []
        if args.link_mbps:
            args.link = Link(args.link_mbps, args.delay_ms)
            proxy = await stack.enter_async_context(simulated_link(port, profile=args.link))
            flags = [f"--host-resolver-rules=MAP 127.0.0.1:{port} 127.0.0.1:{proxy}"]
        if args.simulate_hz:
            flags += ["--enable-begin-frame-control", "--run-all-compositor-stages-before-draw"]
        environment = dict(os.environ)
        if args.vulkan:
            flags += [
                "--enable-gpu",
                "--use-gl=angle",
                "--use-angle=vulkan",
                "--enable-features=Vulkan",
                "--disable-vulkan-surface",
            ]
            environment["VK_DRIVER_FILES"] = "/usr/share/vulkan/icd.d/nvidia_icd.json"
        browser = await pw.chromium.launch(args=flags, env=environment)
        stack.push_async_callback(browser.close)
        client = await browser.new_browser_cdp_session()
        gpu = (await client.send("SystemInfo.getInfo"))["gpu"]
        await client.detach()
        renderer_name = gpu["auxAttributes"].get("glRenderer", "")
        if args.vulkan and (
            "NVIDIA" not in renderer_name or gpu["featureStatus"].get("2d_canvas") != "enabled"
        ):
            raise RuntimeError("Expected an accelerated NVIDIA canvas")
        async with vm_contention_test.compete(args.load, 5000, 6) if args.load else nullcontext() as job:
            result = await play(browser, url, desktop, args)
        result.update(
            chromium=browser.version,
            tempest=args.tempest,
            simulated_refresh_hz=args.simulate_hz,
            vulkan=args.vulkan,
            gl_renderer=renderer_name,
            browser_acceleration={
                k: gpu["featureStatus"].get(k)
                for k in ("2d_canvas", "gpu_compositing", "rasterization", "video_decode")
            },
            renderer=renderer,
            streams=desktop.streams,
            capture=desktop.capture,
            samples=samples,
            renders=renders,
            encoded=desktop.encoded,
            traffic=desktop.traffic,
            job=job,
        )
    result["bitstreams"] = [
        probe(packet, codec.startswith("av1"))
        for packet, codec in zip(desktop.first, desktop.codecs, strict=True)
    ]
    result["bitstream"] = result["bitstreams"][0]
    result["summary"] = summary(result)
    result["render_hz"] = hz
    if args.clip:
        if result["bitstream"]["codec_name"] != "av1":
            raise ValueError("Cannot save AV1 clip after codec fallback")
        stream = desktop.streams[0]
        save_clip(args.clip, desktop.clip, desktop.size, stream["fps"])
        with args.clip.open("rb") as clip:
            result["clip_sha256"] = hashlib.file_digest(clip, "sha256").hexdigest()
        result["clip_frames"] = len(desktop.clip)
        result["scene_id"] = lab.scene_id(folder)
        rates = desktop_rates(args.height, stream["codec"], stream.get("fast"))
        result["target_mbps"] = rates[stream["fps"]][stream["quality"]]
    return result


def save_clip(path, frames, size, fps):
    # A separately requested file contains only the first bounded synthetic
    # AV1 sequence. Never splice a new encoder after a bandwidth change.
    if not 1 <= len(frames) <= 240 or sum(map(len, frames)) > 127 << 20:
        raise ValueError("Unexpected clip size")
    with path.open("xb") as out:
        os.fchmod(out.fileno(), 0o600)
        out.write(struct.pack("<4sHH4sHHIIII", b"DKIF", 0, 32, b"AV01", *size, fps, 1, len(frames), 0))
        for index, data in enumerate(frames):
            out.write(struct.pack("<IQ", len(data), index))
            out.write(data)


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, required=True)
    parser.add_argument("--wait", type=int, choices=range(901), default=0, metavar="SECONDS")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--clip", type=Path, help="Also save up to 240 initial AV1 packets in a new IVF")
    parser.add_argument("--height", type=int, choices=(1080, 1440, 2160), required=True)
    parser.add_argument("--fps", type=int, choices=(30, 60, 120), required=True)
    parser.add_argument("--quality", choices=tuple(RATES[1080][30]), default="balanced")
    parser.add_argument("--render-fps", type=int, choices=range(30, 241), metavar="HZ")
    parser.add_argument("--seconds", type=int, default=12, choices=range(3, 61), metavar="SECONDS")
    parser.add_argument("--codec", choices=("auto", "av1", "h264"), default="auto")
    parser.add_argument("--load", type=Path)
    parser.add_argument(
        "--simulate-decode-ms",
        type=int,
        choices=range(1, 81),
        metavar="MS",
        help="After three seconds, serialize delivery of full-size decoder outputs at this interval",
    )
    parser.add_argument("--tempest", action="store_true", help="Use the storm variant of the shader")
    parser.add_argument(
        "--simulate-hz",
        type=int,
        choices=(60, 90, 120, 144, 165, 240),
        help="Request headless compositor frames at this frequency. Not a display measurement.",
    )
    parser.add_argument(
        "--dpr", type=float, choices=(1, 1.25, 2), default=1, help="Emulated device pixel ratio"
    )
    parser.add_argument(
        "--display-height",
        type=int,
        choices=(1080, 1440, 2160),
        help="Emulated display height in device pixels",
    )
    parser.add_argument("--vulkan", action="store_true", help="Use Chromium's NVIDIA Vulkan canvas")
    changes = parser.add_mutually_exclusive_group()
    changes.add_argument(
        "--delay-bursts",
        action="store_true",
        help="Add 160, 245 and 180 ms of temporary one-way delay in both directions",
    )
    changes.add_argument(
        "--dip",
        type=int,
        choices=range(2, 41),
        metavar="MBPS",
        help="Simulate a drop for four seconds and restore",
    )
    parser.add_argument(
        "--auto-restore", action="store_true", help="Observe automatic recovery after --dip"
    )
    parser.add_argument("--link-mbps", type=int, choices=range(2, 501), metavar="MBPS")
    parser.add_argument("--delay-ms", type=int, choices=range(201), metavar="MS", help="One-way link delay")
    parser.add_argument("--cpu", action="store_true", help="Inject NVENC failure and test real libx264")
    parser.add_argument(
        "--reject-fast",
        action="store_true",
        help="Fail only the faster NVENC mode and test the normal hardware rate",
    )
    parser.add_argument(
        "--exercise", action="store_true", help="Check positioning, HUD, resize and reconnect"
    )
    args = parser.parse_args()
    if args.fps not in RATES[args.height] | FAST_DESKTOP.get(args.height, {}):
        parser.error("Choose a rate available at this height")
    if args.reject_fast and (
        args.cpu or args.clip or args.codec == "h264" or args.fps in RATES[args.height]
    ):
        parser.error("Choose a fast AV1 rate without --cpu or --clip to test hardware retry")
    if args.simulate_decode_ms and (args.seconds < 6 or args.clip):
        parser.error("Allow at least six seconds without --clip to simulate slow decode")
    if args.auto_restore and not args.dip:
        parser.error("Automatic recovery observation requires --dip")
    if args.dip or args.delay_bursts:
        args.link_mbps = args.link_mbps or 160
        if args.seconds < 15:
            parser.error("Allow at least 15 seconds for link changes")
        if args.dip and args.dip >= args.link_mbps:
            parser.error("Choose a dip below the initial bandwidth")
    if args.delay_ms is not None and not args.link_mbps:
        parser.error("Specify a link speed with --delay-ms")
    if args.link_mbps and args.delay_ms is None:
        args.delay_ms = 10
    if args.cpu and args.codec == "h264":
        parser.error("The failure injection expects an AV1 client")
    if args.clip and (
        args.clip.exists()
        or args.clip.suffix != ".ivf"
        or args.clip.with_suffix(".json") != args.out
        or args.cpu
        or args.codec == "h264"
    ):
        parser.error("Use a new AV1 .ivf path next to its matching .json report")
    if args.out.exists():
        parser.error("Choose a fresh report path")
    try:
        with lab.trial(args.lock, wait=args.wait, tempest=args.tempest) as (folder, status):
            result = asyncio.run(lab.bounded(measure(folder, args), args.seconds + 35))
    except* host.Refused as group:
        # A refusal can also come from the monitor inside the task group.
        reason = group
        while isinstance(reason, BaseExceptionGroup):
            reason = reason.exceptions[0]
        parser.exit(75, f"Yielding: {reason}\n")
    result["idle"] = status
    with args.out.open("x") as out:
        os.fchmod(out.fileno(), 0o600)
        json.dump(result, out)
    print(
        result["renderer"], result["capture"], result["bitstream"], result["format"], result["presentation"]
    )
    print(result["summary"])
    print(result["errors"])


if __name__ == "__main__":
    cli()
