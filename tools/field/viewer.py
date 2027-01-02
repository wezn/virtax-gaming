"""Client-side observers. Only the throwaway test game receives generated input."""

import asyncio
import ctypes as ct
import json
import os
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path

import aiohttp

from clients.native.access import Access, Gateway
from clients.native.hit_sync import Hits
from clients.native.media import Player
from clients.native.playback import Playback

from .timing import Invalid
from .transport import Failed

HERE = Path(__file__).parent
ROOT = HERE.parents[1]


def now():
    return time.perf_counter_ns() / 1e6


def schedule(seconds):
    """Same scene and changing phase against vsync. Always finish released."""
    presses = []
    at = 125
    while at < seconds * 1000 - 650:
        presses.extend([at, at + 162 + len(presses) * 13 % 61])
        at += 385 + len(presses) * 17 % 73
    return presses


async def calibration(http, access, nonce, samples, count=8):
    for _ in range(count):
        before = now()
        async with http.get(access.origin + "/field/time", allow_redirects=False) as response:
            proof, received, sent = await response.json()
        after = now()
        if proof != nonce:
            raise Invalid("forwarded test port changed")
        samples.append([before, received, sent, after])


async def settled(check, raise_window, seconds=15, steady=1):
    """Wait out window animations and tiling. Report only what never settled.

    macOS can bring the process to the front before its first window accepts
    keys, and then never gives that window focus. Ask again once a second.
    """
    began = asked = now()
    since = None
    while True:
        problem = check()
        if problem:
            since = None
            if now() - began > seconds * 1000:
                raise Failed(problem)
            if problem == "focus" and now() - asked >= 1000:
                raise_window()
                asked = now()
        else:
            since = since or now()
            if now() - since >= steady * 1000:
                return
        await asyncio.sleep(0.05)


class Scores(Hits):
    def picture(self, scored, drawn):
        if not scored:
            self.reset.set()
        elif self.hit and self.hit["draw"] is None:
            self.hit["draw"] = drawn
            self.confirmed.set()


class Native:
    def __init__(self, api, access, job, nonce):
        self.access = access
        self.api = api
        self.nonce = nonce
        self.job = job
        self.frames = []
        self.edges = []
        self.sync = []
        self.current = None
        self.changed = asyncio.Event()
        self.dark = asyncio.Event()
        self.scores = None
        self.generation = 0
        self.hardware_frames = 0
        self.formats = set()
        self.audio_packets = 0
        self.numbers = (ct.c_int * 5)()
        self.sizes = set()
        self.ready = False

    def window(self, playback):
        """A viewer ignores keys without focus, so never press before it has it."""
        player = playback.player
        output = (ct.c_int * 4)()
        if not player.lib.vx_focused(player.handle) or not playback.controls.focused:
            return "focus"
        if self.display(player.handle, output) or output[3]:
            return "screen"
        return None

    def frame(self, playback, picture, timing, received, drawn):
        present = now()
        player = playback.player
        if self.ready and not player.lib.vx_focused(player.handle):
            raise Failed("focus")
        if self.info(player.handle, self.numbers) != 0:
            raise Invalid("missing decoded picture")
        serial, scored, fmt, width, height = self.numbers
        self.sizes.add((width, height))
        self.formats.add(fmt)
        if picture.sequence == 1:
            self.generation += 1
        if timing.downloaded_bytes:
            self.hardware_frames += 1
        if picture.flight:
            lit = bool(picture.flight.controls & 16)
            serial = picture.flight.milliseconds
        else:
            lit = timing.lamp > 190 if timing.lamp < 60 or timing.lamp > 190 else None
        received /= 1e6
        drawn /= 1e6
        row = {
            "generation": self.generation,
            "id": picture.sequence,
            "received": received,
            "draw": drawn,
            "present": present,
            "down": lit,
            "ack": picture.flight.ack if picture.flight else 0,
            "serial": serial
            if serial >= 0 and not self.job["simulate"] and (picture.flight or self.job["stages"])
            else None,
            "decode_us": timing.decode_us,
            "download_us": timing.download_us,
            "upload_us": timing.upload_us,
            "draw_us": timing.draw_us,
        }
        self.frames.append(row)
        if self.scores:
            self.scores.picture(scored, drawn)
        if lit is False:
            self.dark.set()
        if self.current and received >= self.current["at"] and lit is self.current["down"]:
            self.edges.append({**self.current, "generation": self.generation, "id": picture.sequence})
            self.current = None
            self.changed.set()

    def audio(self, packet, queued):
        self.audio_packets += 1
        if self.scores and (hit := self.scores.hit) and hit["sound"] is None:
            if packet.opus or len(packet.data) != 1920:
                raise Invalid("expected 10 ms stereo PCM")
            if (frames := self.onset()) >= 0:
                hit["sound"] = now() + frames / 48

    async def change(self, playback, down):
        self.changed.clear()
        self.current = {"at": now(), "down": down}
        for event in await playback.key(44, down):
            await playback.send(event)
        await asyncio.wait_for(self.changed.wait(), 4)

    async def exercise(self, playback):
        if not self.job["headless"]:
            lib, handle = playback.player.lib, playback.player.handle
            lib.vx_field_raise.argtypes = (ct.c_void_p,)
            lib.vx_field_raise.restype = None
            await settled(lambda: self.window(playback), lambda: lib.vx_field_raise(handle))
            self.ready = True
        await asyncio.wait_for(self.dark.wait(), 10)
        await self.change(playback, True)
        await self.change(playback, False)
        await asyncio.sleep(1)
        await calibration(self.api.http, self.access, self.nonce, self.sync)
        self.start = now()
        cpu = time.process_time()
        next_sync = 10000
        for i, delay in enumerate(schedule(self.job["seconds"])):
            if delay >= next_sync:
                await calibration(self.api.http, self.access, self.nonce, self.sync, count=1)
                next_sync += 10000
            await asyncio.sleep(max(0, self.start + delay - now()) / 1000)
            await self.change(playback, not i % 2)
        await asyncio.sleep(max(0, self.start + self.job["seconds"] * 1000 - now()) / 1000)
        self.end = now()
        self.cores = (time.process_time() - cpu) * 1000 / (self.end - self.start)
        await calibration(self.api.http, self.access, self.nonce, self.sync)
        self.hits = []
        if self.job["hits"]:
            self.scores = Scores()
            self.hits = await self.scores.exercise(playback, self.job["hits"])


async def native(job, access, nonce):
    headless = job["headless"]
    if headless:
        os.environ["SDL_AUDIODRIVER"] = "dummy"
    async with Gateway(access) as api:
        games = await api.games(job["codec"], job["fps"], "balanced")
        (game,) = games.values()
        if game.key != job["game"] or game.mode.height != 1080 or game.entry["phase"] != "ready":
            raise Invalid("unexpected test tenant")
        command = await api.prepare(game)
        with Player(
            game.mode, headless=headless, decoder=job["decoder"], audio=game.key == "range"
        ) as player:
            probe = Native(api, access, job, nonce)
            probe.onset = player.lib.vx_field_onset
            probe.onset.argtypes = ()
            probe.onset.restype = ct.c_int
            probe.info = player.lib.vx_field_info
            display = probe.display = player.lib.vx_field_display
            for fn in (probe.info, display):
                fn.argtypes = ct.c_void_p, ct.POINTER(ct.c_int)
                fn.restype = ct.c_int
            playback = Playback(player, game)
            if not headless:
                place = player.lib.vx_field_place
                place.argtypes = (ct.c_void_p,)
                place.restype = ct.c_int
                if place(player.handle):
                    raise Failed("screen")
            async with api.attach(game, command) as (socket, _):
                await playback.run(socket, probe=probe, interactive=not headless)
            if not hasattr(probe, "hits"):
                raise Invalid("interrupted native playback")
            output = (ct.c_int * 4)()
            if not headless and (display(player.handle, output) or output[3]):
                raise Failed("screen")
            data = {
                name: getattr(probe, name) for name in ("frames", "edges", "sync", "start", "end", "hits")
            }
            return {
                **data,
                "format_ok": probe.sizes == {(1920, 1080)}
                and len(probe.formats) == 1
                and probe.formats <= {1, 2},
                "decoded_size": list(next(iter(probe.sizes))) if len(probe.sizes) == 1 else None,
                "pixel_format": {1: "NV12", 2: "I420"}.get(next(iter(probe.formats)))
                if len(probe.formats) == 1
                else None,
                "output": list(output)[1:3],
                "hz": output[0] or None,
                "decoder": player.backend,
                "hardware_decode": player.backend != "cpu" and probe.hardware_frames == len(probe.frames),
                "renderer": player.renderer,
                "vsync": player.vsync,
                "audio_packets": probe.audio_packets,
                "audio_drops": playback.audio_drops,
                "cores": probe.cores,
            }


@asynccontextmanager
async def browser(headless):
    if headless:
        from clients.native.browser_fixture import browser as software

        async with software() as instance:
            yield instance
        return

    from playwright.async_api import async_playwright

    # The normal display, sound service and hardware acceleration, with a
    # disposable browser home and no access to an existing browser profile.
    executable = os.environ.get("VIRTAX_TEST_CHROMIUM")
    if executable is not None and not os.path.isabs(executable):
        raise Invalid("expected an absolute browser path")
    env = {
        k: os.environ[k]
        for k in (
            "DISPLAY",
            "WAYLAND_DISPLAY",
            "XAUTHORITY",
            "XDG_RUNTIME_DIR",
            "PATH",
            "LANG",
            "DBUS_SESSION_BUS_ADDRESS",
            "PULSE_SERVER",
            "TMPDIR",
        )
        if k in os.environ
    }
    with tempfile.TemporaryDirectory() as home:
        env["HOME"] = home
        async with async_playwright() as pw:
            instance = await pw.chromium.launch(
                headless=False,
                chromium_sandbox=True,
                env=env,
                executable_path=executable,
            )
            try:
                yield instance
            finally:
                await instance.close()


async def check_window(cdp):
    # A headless shell may report fullscreen and dispatch animation callbacks.
    # Never count its virtual screen as a window on the field device.
    version = await cdp.send("Browser.getVersion")
    if not version.get("userAgent") or "HeadlessChrome/" in version["userAgent"]:
        raise Invalid("remote trial needs a full Chromium window")


async def chromium(job, access, nonce):
    script = (HERE / "observe.js").read_text() + "\n" + (ROOT / "clients/native/hit_sync.js").read_text()
    config = {
        k: job[k] for k in ("game", "fps", "codec", "seconds", "hits", "simulate", "headless", "stages")
    }
    async with browser(job["headless"]) as instance:
        page = await instance.new_page(no_viewport=True, accept_downloads=False)
        errors = []
        page.on("pageerror", lambda _: errors.append(True))
        cdp = await instance.new_browser_cdp_session()
        if not job["headless"]:
            await check_window(cdp)
        features = (await cdp.send("SystemInfo.getInfo"))["gpu"]["featureStatus"]
        gpu = all(str(features.get(k)).startswith("enabled") for k in ("2d_canvas", "gpu_compositing"))
        media = await page.context.new_cdp_session(page)
        decoders = set()

        def observe(event):
            for item in event["properties"]:
                if item["name"] in ("kVideoDecoderName", "video_decoder"):
                    decoders.add(item["value"])

        media.on("Media.playerPropertiesChanged", observe)
        await media.send("Media.enable")
        await page.add_init_script("window.fieldJob = " + json.dumps(config) + ";\n" + script)
        await page.goto(access.origin + "/#" + access.token)
        await page.locator("#vmTab").click()
        await page.locator(f'.game[data-id="{job["game"]}"] .card').click()
        async with asyncio.timeout(15):
            await page.evaluate("() => window.fieldReady")

        if not job["headless"]:
            # Playwright has no name for this permission. Grant it to this page's context only.
            target = (await media.send("Target.getTargetInfo"))["targetInfo"]
            await cdp.send(
                "Browser.grantPermissions",
                {
                    "origin": access.origin,
                    "permissions": ["windowManagement"],
                    "browserContextId": target["browserContextId"],
                },
            )
            window = (await media.send("Browser.getWindowForTarget"))["windowId"]
            bounds = await page.evaluate("() => fieldPrimary()")
            await cdp.send("Browser.setWindowBounds", {"windowId": window, "bounds": bounds})
            await page.locator("#full").click()
            if problem := await page.evaluate("() => fieldSettled()"):
                raise Failed("focus" if problem == "focus" else "screen")

        async def cpu():
            rows = (await cdp.send("SystemInfo.getProcessInfo"))["processInfo"]
            return {row["id"]: row["cpuTime"] for row in rows}

        await page.evaluate("nonce => fieldWarm(nonce)", nonce)
        before = await cpu()
        start = now()
        await page.evaluate("args => fieldMeasure(args)", [nonce, schedule(job["seconds"])])
        elapsed = now() - start
        after = await cpu()
        hits = await page.evaluate("n => measureHits(n)", job["hits"]) if job["hits"] else []
        data = await page.evaluate("nonce => fieldCollect(nonce)", nonce)
        if errors:
            raise Invalid("browser playback error")
        cores = None
        if before.keys() == after.keys():
            cores = 1000 * (sum(after.values()) - sum(before.values())) / elapsed
        hard = {"VideoToolboxVideoDecoder", "VaapiVideoDecoder", "V4L2VideoDecoder", "D3D11VideoDecoder"}
        soft = {"FFmpegVideoDecoder", "Dav1dVideoDecoder", "VpxVideoDecoder"}
        return {
            **data,
            "hits": hits,
            "pixel_format": data["formats"][0]
            if len(data["formats"]) == 1 and data["formats"][0] in ("NV12", "I420")
            else None,
            "chrome": instance.version,
            "renderer": "gpu-canvas" if gpu else "canvas",
            "decoder": next(iter(decoders))
            if len(decoders) == 1 and decoders <= hard | soft
            else "unknown",
            "hardware_decode": True
            if decoders and decoders <= hard
            else False
            if decoders and decoders <= soft
            else None,
            "cores": cores,
        }


async def measure(job, private):
    port = private["port"]
    if type(port) is not int or not 1024 <= port <= 65535:
        raise Invalid("invalid test port")
    access = Access(f"http://127.0.0.1:{port}", private["token"])
    async with aiohttp.ClientSession() as http:
        await calibration(http, access, private["nonce"], [])
    return await (native if job["viewer"] == "native" else chromium)(job, access, private["nonce"])
