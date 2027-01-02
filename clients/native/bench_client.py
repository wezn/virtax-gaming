"""The measured process tree for one disposable benchmark. Read the job only from a pipe."""

import asyncio
import json
import os
import sys
import time
from pathlib import Path

from tools.launcher import capacity_host

from .access import Access, Gateway
from .login import private_process
from .media import Player
from .playback import Playback

HERE = Path(__file__).parent
CLOCK = time.perf_counter_ns


def tree(pid):
    result = {pid}
    for path in Path("/proc", str(pid), "task").glob("*/children"):
        try:
            for child in path.read_text().split():
                result.update(tree(int(child)))
        except (FileNotFoundError, ProcessLookupError):
            continue
    return result


class Meter:
    """Linux CPU seconds and proportional memory of the viewer, excluding the launcher."""

    def __init__(self):
        self.pids = tree(os.getpid())
        self.cpu = capacity_host.process_cpu(self.pids)
        self.at = time.perf_counter()

    def finish(self):
        elapsed = time.perf_counter() - self.at
        cpu = capacity_host.process_cpu(self.pids) - self.cpu
        if tree(os.getpid()) != self.pids or elapsed <= 0 or cpu < 0:
            raise RuntimeError("Viewer process set changed")
        memory = capacity_host.mapped(self.pids)
        if memory["unreadable"]:
            raise RuntimeError("Viewer memory accounting unavailable")
        return {
            "cores": cpu / elapsed,
            "pss_mib": memory["pss_mib"],
            "at": self.at,
            "processes": len(self.pids),
            "seconds": elapsed,
        }


class Probe:
    def __init__(self, config):
        self.config = config
        self.frames = []
        self.sound = []
        self.inputs = []
        self.colors = []
        self.edge = None
        self.unlit = asyncio.Event()
        self.changed = asyncio.Event()
        self.warm = asyncio.Event()
        self.done = asyncio.Event()
        self.audio_packets = 0
        self.hits = []
        self.probe = None

    def frame(self, playback, picture, timing, received, drawn):
        row = {
            "id": picture.sequence,
            "received": received / 1e6,
            "draw": drawn / 1e6,
            "bytes": timing.packet_bytes,
            "queued": 0,
            **{
                name: getattr(timing, name)
                for name, _ in timing._fields_
                if name not in ("lamp", "packet_bytes")
            },
        }
        if self.config.get("finish"):
            self.graphics.finish()
        if self.config.get("gpu"):
            row["done"] = CLOCK() / 1e6
        self.frames.append(row)
        if self.probe:
            self.probe.picture(playback.player, row["draw"])
        if self.config["colors"] and picture.sequence in self.config["colors"]:
            mode, player = playback.game.mode, playback.player
            if self.config.get("gpu"):
                # Draw the same picture again and read the window before it is presented.
                player.draw()
                pixels = player.read(0, 0, mode.width, mode.height)
                player.present()

            def rgb(x, y):
                if not self.config.get("gpu"):
                    return player.rgb(x, y)
                at = 4 * (y * mode.width + x)
                return pixels[at : at + 3]

            self.colors += [
                value
                for y in range(4, mode.height, 8)
                for x in range(4, mode.width, 8)
                for value in rgb(x, y)
            ]
        if self.config["replay"]:
            if picture.sequence == self.config["fps"]:
                self.warm.set()
            if picture.sequence == self.config["frames"]:
                self.done.set()
        else:
            if picture.flight:
                lit = bool(picture.flight.controls & 16)
            elif timing.lamp > 190 or timing.lamp < 60:
                lit = timing.lamp > 190
            else:
                return
            if not lit:
                self.unlit.set()
            if not self.edge:
                return
            down, start = self.edge
            if lit == down:
                self.inputs.append((drawn - start) / 1e6)
                self.changed.set()
                self.edge = None

    def audio(self, packet, queued):
        self.audio_packets += 1
        self.sound.append(
            {
                "index": self.audio_packets + self.playback.audio_drops,
                "queued": queued,
                "start": CLOCK() / 1e6 + queued,
            }
        )

        if self.probe:
            self.probe.audio(packet, self.sound[-1]["start"])

    async def change(self, playback, down):
        self.changed.clear()
        self.edge = (down, CLOCK())
        for event in await playback.key(44, down):
            await playback.send(event)
        async with asyncio.timeout(6):
            await self.changed.wait()

    async def exercise(self, playback):
        await playback.ready.wait()
        cfg = self.config
        if cfg["colors"]:
            await self.warm.wait()
            return
        if cfg["replay"]:
            await self.warm.wait()
            self.begin = cfg["fps"]
            meter = Meter()
            await self.done.wait()
        else:
            # Mirror vm_bench.js. The opening press/release is outside the
            # steady-state distribution. Use the marker on the drawn picture.
            await asyncio.wait_for(self.unlit.wait(), 6)
            await self.change(playback, True)
            await self.change(playback, False)
            self.inputs.clear()
            await asyncio.sleep(1.4)
            self.begin = len(self.frames)
            meter = Meter()
            for i in range(cfg["samples"]):
                await asyncio.sleep((23 + (i * 17) % 43) / 1000)
                await self.change(playback, i % 2 == 0)
        self.end = len(self.frames)
        self.usage = meter.finish()
        if cfg.get("hits"):
            from .hit_sync import Hits

            self.probe = Hits()
            self.hits = await self.probe.exercise(playback, cfg["hits"])
        if cfg["replay"]:
            await asyncio.sleep(0.06)


async def native(config, access, ca):
    probe = Probe(config)
    async with Gateway(access, ca=ca) as api:
        game = (await api.games(config["codec"], config["fps"], "balanced"))[config["game"]]
        command = await api.prepare(game)
        gpu = bool(config.get("gpu"))
        if gpu:
            from .gpu_probe import Graphics, offscreen

            await asyncio.to_thread(offscreen)
        with Player(
            game.mode,
            headless=not gpu,
            hidden=gpu,
            presenter="direct" if gpu else "auto",
            decoder=config["decoder"],
            audio=game.key != "slipstream",
        ) as player:
            if gpu:
                player.lib.vx_show(player.handle)
                probe.graphics = Graphics()
            playback = Playback(player, game)
            probe.playback = playback
            async with api.attach(game, command) as (ws, _):
                await playback.run(ws, probe=probe, interactive=False)
            if config["colors"]:
                return {"colors": probe.colors}
            return {
                "frames": probe.frames,
                "audio": probe.sound,
                "audioPackets": probe.audio_packets + playback.audio_drops,
                "begin": probe.begin,
                "end": probe.end,
                "inputs": probe.inputs,
                "hits": probe.hits,
                "usage": probe.usage,
                "renderer": player.renderer,
                "backend": player.backend,
                "width": player.mode.width,
                "height": player.mode.height,
                "codec": player.mode.codec,
                "changes": playback.changes,
                "pictures": playback.frames,
                "sockets": 1,
                "queueMax": 1,
            }


async def chromium(config, bookmark):
    from playwright.async_api import expect

    from . import browser_fixture

    # Same local-only Playwright software fixture as the browser library tests.
    # No external origins, profile, test CA exceptions or sign-in are involved.
    access = Access.bookmark(bookmark)
    if access.account:
        raise RuntimeError("Expected the benchmark's private loopback library")
    script = (HERE / "observe.js").read_text()
    if not config["replay"]:
        script += "\n" + (HERE.parents[1] / "tools/launcher/vm_bench.js").read_text()
    if config.get("hits"):
        script += "\n" + (HERE / "hit_sync.js").read_text()
    # The web player prefers 10-bit AV1, then 8-bit. Hide the formats that
    # would not match so both viewers get the same stream.
    hidden = {"av1-10": "/^$/", "av1": r"/^av01.*\.10$/"}.get(config["codec"], "/^av01/")
    script += f"""
        {{
          const check = VideoDecoder.isConfigSupported.bind(VideoDecoder)
          VideoDecoder.isConfigSupported = c => {hidden}.test(c.codec)
            ? Promise.resolve({{supported:false}}) : check(c)
        }}"""
    script += f"""
        localStorage.setItem("virtax-fps", "{config["fps"]}")
        localStorage.setItem("virtax-quality", "balanced")
        window.checkColors = {json.dumps(config["colors"])}
        window.finishDraws = {json.dumps(bool(config.get("finish")))}
    """
    async with browser_fixture.browser(gpu=config.get("gpu", False)) as browser:
        page = await browser.new_page(viewport={"width": 1456, "height": 864})
        errors = []
        page.on("pageerror", lambda _: errors.append(True))
        await page.add_init_script(script)
        await page.goto(bookmark)
        await page.locator("#vmTab").click()
        if not config["replay"]:
            await page.evaluate("() => armStartup()")
        await page.locator(f'.game[data-id="{config["game"]}"] .card').click()
        if config["colors"]:
            await page.wait_for_function("n => sample.frames.length >= n", arg=config["fps"], timeout=8000)
            return {"colors": await page.evaluate("sample.colors")}
        if config["replay"]:
            begin = config["fps"]
            await page.wait_for_function("n => sample.frames.at(-1)?.id >= n", arg=begin, timeout=6000)
            meter = Meter()
            end = config["frames"]
            await page.wait_for_function("n => sample.pictures >= n", arg=end)
            usage = meter.finish()
            await page.wait_for_timeout(60)
            inputs = []
        else:
            await expect(page.locator("#stats")).to_contain_text("fps", timeout=12000)
            await page.wait_for_timeout(400)
            meter = Meter()
            begin, end, inputs = await page.evaluate(
                """async n => {
              const begin = sample.frames.length
              const result = await measureGame(n)
              return [begin, sample.frames.length, result.inputs]
            }""",
                config["samples"],
            )
            usage = meter.finish()
        hits = await page.evaluate("n => measureHits(n)", config["hits"]) if config.get("hits") else []
        result = await page.evaluate("sample")
        if errors:
            raise RuntimeError("Browser reported a playback error")
        result.update(
            begin=begin,
            end=end,
            inputs=inputs,
            hits=hits,
            usage=usage,
            backend="WebCodecs",
            renderer="canvas",
            chromium=browser.version,
        )
        return result


async def main():
    private_process()
    os.environ["SDL_AUDIODRIVER"] = "dummy"
    job = json.load(sys.stdin)
    config = job["config"]
    if config["client"] == "chromium":
        return await chromium(config, job["bookmark"])
    access = Access(**job["player"]) if "player" in job else Access.bookmark(job["bookmark"])
    return await native(config, access, job.get("ca"))


if __name__ == "__main__":
    try:
        print(json.dumps(asyncio.run(main()), separators=(",", ":"), allow_nan=False))
    except Exception as failure:
        # A browser or transport exception can contain a private URL.
        print(json.dumps({"error": type(failure).__name__}))
        raise SystemExit(1) from None
