"""Exercise the library and both NVENC codecs without reading the owner's apps or display."""

import asyncio
import secrets
import socket
import tempfile
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from playwright.async_api import async_playwright, expect

from tools import gamecast
from tools.launcher import server, session
from tools.launcher.library import Library, write
from tools.launcher.quality import AV1_DEEP, FAST_DESKTOP, RATES, desktop_rates


class Fixture:
    """Play a generated test pattern. Test input never reaches the desktop."""

    def __init__(self):
        self.lock = asyncio.Lock()
        self.session = None
        self.inputs = []
        self.clicked = asyncio.Event()
        self.streams = []
        self.viewer = None

    def current(self):
        return self.session

    async def start(self, key, height, fps, on_stop):
        assert self.session is None
        self.session = {
            "sid": "0123456789abcdef",
            "app": key,
            "name": "Test",
            "height": height,
            "fps": fps,
            "tunable": True,
            "fastDesktop": height in FAST_DESKTOP,
            "autoMouse": True,
            "running": False,
            "message": "",
            "action": "",
            "prism": key == "prism",
        }

    async def control(self, sid, command):
        assert self.session["sid"] == sid and command == "stop"
        self.session = None

    async def bridge(self, ws, sid, settings):
        assert self.session["sid"] == sid
        self.viewer = ws
        self.streams.append(settings)
        pending = set()

        async def receive():
            async for msg in ws:
                data = msg.json()
                if data[0] == "ack":
                    pending.discard(data[1])
                else:
                    self.inputs.append(data)
                    if data == ["button", 0, False]:
                        self.clicked.set()
                        if self.session and self.session["prism"]:
                            await ws.send_bytes(b"\x03")

        height = self.session["height"]
        options = settings.copy()
        fps = options.pop("fps")
        if fast := options.pop("fast", None):
            options["rates"] = desktop_rates(height, options["codec"], fast)
        tasks = [
            asyncio.create_task(receive()),
            asyncio.create_task(session.capture(ws, fps, pending, (height * 16 // 9, height), **options)),
        ]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


def pattern(fps, size):
    width, height = size
    # Discard clock drift during NVENC startup. Otherwise the synthetic
    # source bursts through the first half-second of frames to catch up.
    return f"""ffmpeg -loglevel error -nostdin -f lavfi
        -i color=c=green:s={width}x{height}:r={fps} -vf realtime=limit=0.1""".split()


async def end_session(page, fixture):
    # The session banner is already invisible behind the player. Wait for
    # the stop itself before closing a tab or starting the next desktop.
    await page.locator("#player .end").click()
    async with page.expect_response("**/api/stop") as stopped:
        await page.locator("#confirm .danger").click()
    assert (await stopped.value).ok and fixture.current() is None
    await expect(page.locator("#shell")).to_be_visible()
    await expect(page.locator("#now")).to_be_hidden()


async def check(browser, url, fixture, codec):
    page = await browser.new_page(viewport={"width": 1280, "height": 832})
    page.set_default_timeout(9000)
    errors = []
    page.on("pageerror", lambda err: errors.append(err.message))
    if codec == "h264":
        await page.add_init_script("""const original = VideoDecoder.isConfigSupported.bind(VideoDecoder)
          VideoDecoder.isConfigSupported = async config => config.codec.startsWith('av01')
            ? {supported:false} : original(config)""")
    await page.goto(url)
    await expect(page.locator("h1")).to_have_text("Vector Range")
    await page.locator("#save").click()
    await page.locator("nav [data-tab=favorites]").click()
    await expect(page.locator(".card")).to_have_count(1)
    await page.locator("nav [data-tab=library]").click()
    await page.locator("#add").click()
    await page.locator("input[name=title]").fill("<b>Local shortcut</b>")
    await page.locator("input[name=number]").fill("620")
    await page.locator("#shortcut .accent").click()
    await expect(page.locator("#shortcut")).to_be_hidden()
    await expect(page.locator(".card")).to_have_count(2)
    await page.locator("#query").fill("shortcut")
    await expect(page.locator(".card")).to_have_count(1)
    await expect(page.locator(".caption strong")).to_have_text("<b>Local shortcut</b>")
    await page.locator(".game").hover()
    await page.locator(".remove").click()
    await page.locator("#confirm .danger").click()
    await expect(page.locator("#empty")).to_be_visible()
    await page.locator("nav [data-tab=home]").click()
    await page.locator("#save").click()
    await expect(page.locator("#save")).to_have_attribute("aria-pressed", "false")
    await page.locator("#settings").click()
    height = 900 if codec == "av1" else 1440
    await page.locator("[name=height]").select_option(str(height))
    await page.locator("[name=fps]").select_option("30")
    await page.locator("[name=quality]").select_option("high")
    await page.locator("#quality .accent").click()
    await page.locator("#play").click()
    await expect(page.locator("#stats")).to_contain_text(f"{height}p")
    await expect(page.locator("#microsoft")).to_be_hidden()
    chosen = AV1_DEEP if codec == "av1" else codec
    assert fixture.streams[-1] == {"codec": chosen, "fps": 30, "quality": "high"}
    await expect(page.locator("#stats")).to_contain_text("Mbps")
    assert await page.locator("canvas").evaluate(
        "c => c.getContext('2d').getImageData(1,1,1,1).data[1] > 80"
    )
    await page.locator("canvas").click()
    await page.mouse.down(button="right")
    await page.mouse.click(650, 400)
    await page.mouse.up(button="right")
    await page.keyboard.press("KeyW")
    await page.locator("#leave").click()
    await expect(page.locator("#now")).to_be_visible()
    await page.reload()
    await page.locator("#resume").click()
    await expect(page.locator("#stats")).to_contain_text(f"{height}p")
    assert fixture.streams[-1] == {"codec": chosen, "fps": 30, "quality": "high"}
    previous = fixture.current()
    await page.locator("#tune").click()
    await expect(page.locator("[name=height]")).to_be_disabled()
    await page.locator("[name=quality]").select_option("balanced")
    await page.locator("[name=fps]").select_option("60")
    await page.locator("#quality .accent").click()
    await expect(page.locator("#stats")).to_contain_text("Mbps")
    assert fixture.current() is previous
    assert fixture.streams[-1] == {"codec": chosen, "fps": 60, "quality": "balanced"}
    for key in (["button", 2, True], ["button", 2, False], ["button", 0, True], ["key", "KeyW", False]):
        assert key in fixture.inputs, (key, fixture.inputs)
    await check_mouse(page, fixture)
    await end_session(page, fixture)
    for width in (320, 390, 768, 1024, 1440):
        await page.set_viewport_size({"width": width, "height": 800})
        assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert not fixture.current() and not errors, errors
    await page.close()
    print(
        f"{codec} {height}p, library, locked and unlocked mouse, controls and reconnect passed", flush=True
    )


async def check_mouse(page, fixture):
    """Use the actual pointer lock and check packets delivered to the fixture."""
    viewer = fixture.viewer
    canvas = page.locator("canvas")
    await page.locator("#lock").click()
    await page.wait_for_function("document.pointerLockElement === document.querySelector('canvas')")
    fixture.inputs.clear()
    fixture.clicked.clear()
    await canvas.evaluate("""c => {
      const raw = {bubbles:true, pointerType:'mouse', movementX:3, movementY:-2}
      c.dispatchEvent(new PointerEvent('pointerrawupdate', raw))
      c.dispatchEvent(new MouseEvent('mousemove', raw))
      document.exitPointerLock()
    }""")
    await page.wait_for_function(
        "!document.pointerLockElement && !document.querySelector('#player.locked')"
    )
    await page.mouse.move(710, 430)
    await page.mouse.move(711, 431)
    await page.mouse.click(711, 431)
    await asyncio.wait_for(fixture.clicked.wait(), timeout=2)
    assert [e for e in fixture.inputs if e[0] == "move"] == [["move", 3, -2]], fixture.inputs
    points = [e for e in fixture.inputs if e[0] == "point"]
    assert len(points) >= 3 and all(e[3:] == [0, 0] for e in points), points

    # Desktop pixels scale with the video. Aim deltas stay in local pixels.
    fixture.inputs.clear()
    fixture.clicked.clear()
    await page.mouse.move(712, 430)
    await page.mouse.move(718, 427)
    await page.mouse.move(20, 20)  # Leave the game for the toolbar.
    await page.mouse.move(750, 450)
    await page.mouse.move(1100, 650)  # A discontinuity must not turn the camera.
    await page.mouse.click(1100, 650)
    await asyncio.wait_for(fixture.clicked.wait(), timeout=2)
    deltas = [e[3:] for e in fixture.inputs if e[0] == "point"]
    assert len(deltas) >= 5 and deltas[:2] == [[1, -1], [6, -3]], deltas
    assert all(d == [0, 0] for d in deltas[2:]), deltas

    await check_game_lock(page, fixture)

    for mode in ("menu", "aim"):
        await page.locator("#tune").click()
        await page.locator("[name=mouse]").select_option(mode)
        await page.locator("#quality .accent").click()
        await expect(canvas).to_be_focused()
        fixture.inputs.clear()
        fixture.clicked.clear()
        await page.mouse.click(650, 400)
        await asyncio.wait_for(fixture.clicked.wait(), timeout=2)
        fixture.clicked.clear()
        await page.mouse.move(653, 402)
        await page.mouse.click(653, 402)
        await asyncio.wait_for(fixture.clicked.wait(), timeout=2)
        motion = [e for e in fixture.inputs if e[0] in ("point", "move")]
        if mode == "menu":
            assert motion and all(e[0] == "point" and len(e) == 3 for e in motion), motion
        else:
            assert motion == [["move", 3, 2]], motion
    assert fixture.viewer is viewer


async def check_game_lock(page, fixture):
    """Follow a game that shows its cursor for an inventory or a pause menu."""
    held = page.locator("#player.locked")
    lock = page.locator("#lock")

    async def cursor(hidden):
        await fixture.viewer.send_bytes(bytes([14, hidden]))

    def keys():
        return [e for e in fixture.inputs if e[0] in ("key", "release")]

    # Choosing the lock in a menu waits for the game.
    await cursor(False)
    await asyncio.sleep(0.1)
    await lock.click()
    await expect(lock).to_have_attribute("aria-pressed", "true")
    await expect(held).to_have_count(0)
    await cursor(True)
    await expect(held).to_have_count(1)

    # Open and close an inventory without letting go of a held key.
    # The first key packet can arrive after keyboard.down() returns.
    fixture.inputs.clear()
    await page.keyboard.down("KeyW")
    for _ in range(3):
        await cursor(False)
        await expect(held).to_have_count(0)
        await cursor(True)
        await expect(held).to_have_count(1)
    # A change during the browser's own transition still settles correctly.
    for hidden in (False, True, False, True):
        await cursor(hidden)
    await asyncio.sleep(0.3)
    await expect(held).to_have_count(1)
    assert keys() == [["key", "KeyW", True]], fixture.inputs
    await page.keyboard.up("KeyW")

    # The same hand movement sends the same distance in both modes.
    travel = """hold => {
      const c = document.querySelector('canvas'), r = c.getBoundingClientRect()
      for (let i = 0; i < 9; i++) c.dispatchEvent(new MouseEvent('mousemove', {bubbles:true,
        clientX:r.left + 90 + i * 2, clientY:r.top + 90, movementX:4, movementY:-2}))
    }"""
    fixture.inputs.clear()
    await page.evaluate(travel)
    await asyncio.sleep(0.1)
    locked = [e[1:] for e in fixture.inputs if e[0] == "move"]
    await cursor(False)
    await expect(held).to_have_count(0)
    fixture.inputs.clear()
    await page.evaluate(travel)
    await asyncio.sleep(0.1)
    free = [e[3:] for e in fixture.inputs if e[0] == "point"]
    assert locked == [[4, -2]] * 9 and free[1:] == locked[1:], (locked, free)

    # The browser takes Esc to release the lock. The game must still get it.
    await cursor(True)
    await expect(held).to_have_count(1)
    fixture.inputs.clear()
    await page.evaluate("Document.prototype.exitPointerLock.call(document)")
    await expect(held).to_have_count(0)
    await asyncio.sleep(0.1)
    assert keys() == [["release"], ["key", "Escape", True], ["key", "Escape", False]], fixture.inputs
    await cursor(False)

    # Closing a menu with Esc locks only after keyup. Chromium would otherwise
    # apply the same press to the new lock and send the game a second Esc.
    fixture.inputs.clear()
    await page.keyboard.down("Escape")
    await cursor(True)
    await asyncio.sleep(0.2)
    await expect(held).to_have_count(0)
    await page.keyboard.up("Escape")
    await expect(held).to_have_count(1)
    assert keys() == [["key", "Escape", True], ["key", "Escape", False]], fixture.inputs
    await cursor(False)
    await expect(held).to_have_count(0)

    # Choosing it again hands the mouse back for good.
    await lock.click()
    await expect(lock).to_have_attribute("aria-pressed", "false")
    await cursor(True)
    await asyncio.sleep(0.2)
    await expect(held).to_have_count(0)


async def check_quality(browser, url, fixture):
    page = await browser.new_page(viewport={"width": 1280, "height": 800}, has_touch=True)
    page.set_default_timeout(12000)
    errors = []
    page.on("pageerror", lambda err: errors.append(err.message))
    await page.goto(url)
    await expect(page.locator("h1")).to_have_text("Vector Range")
    await page.locator("#settings").click()
    await expect(page.locator("#mouseSetting")).to_be_hidden()
    height = page.locator("[name=height]")
    fps = page.locator("[name=fps]")
    quality = page.locator("[name=quality]")
    await expect(height).to_have_value("1080")
    await expect(fps).to_have_value("60")
    await expect(quality).to_have_value("balanced")
    for width, h in ((320, 620), (390, 790), (1280, 800)):
        await page.set_viewport_size({"width": width, "height": h})
        assert await page.locator("#quality").evaluate("el => el.scrollWidth <= el.clientWidth")
    for resolution, modes in RATES.items():
        modes = modes | FAST_DESKTOP.get(resolution, {})
        await height.select_option(str(resolution))
        assert await fps.locator("option").evaluate_all("opts => opts.map(o => Number(o.value))") == list(
            modes
        )
        for frequency, tiers in modes.items():
            await fps.select_option(str(frequency))
            for tier, rate in tiers.items():
                await quality.select_option(tier)
                await expect(quality.locator("option:checked")).to_contain_text(f"{rate} Mbps")
    await height.select_option("1080")
    await fps.select_option("120")
    await quality.select_option("high")
    await page.locator("#quality .accent").click()
    await page.reload()
    await page.locator("#play").click()
    stats = page.locator("#stats")
    await expect(stats).to_contain_text("AV1")
    assert fixture.streams[-1] == {"codec": AV1_DEEP, "quality": "high", "fps": 120}
    previous = fixture.current()
    for new_fps in (120, 60):
        # One stall can be transient. Lower the target after two in succession.
        await fixture.viewer.close(code=1013, message=b"Playback stalled")
        await expect(stats).to_have_text("")
        await expect(stats).to_contain_text("AV1")
        assert fixture.current() is previous
        assert fixture.streams[-1]["fps"] == new_fps
        assert await page.evaluate("localStorage.getItem('virtax-fps')") == "120"
    await page.locator("#tune").click()
    await expect(fps).to_have_value("60")
    await page.locator("[name=mouse]").select_option("aim")
    await page.locator("#quality .accent").click()
    assert await page.evaluate("localStorage.getItem('virtax-fps')") == "120"
    await page.locator("#tune").click()
    await expect(page.locator("[name=mouse]")).to_have_value("aim")
    await quality.select_option("economy")
    await page.locator("#quality .close").click()
    assert await page.evaluate("localStorage.getItem('virtax-quality')") == "high"
    await end_session(page, fixture)
    await page.locator("#settings").click()
    await height.select_option("2160")
    await expect(fps).to_have_value("30")
    await page.locator("#quality .accent").click()
    await page.locator("#play").click()
    await expect(stats).to_contain_text("2160p")
    assert await page.locator("canvas").evaluate("c => [c.width, c.height]") == [3840, 2160]
    await page.locator("#leave").click()
    await expect(page.locator("#now")).to_be_visible()
    await check_cpu_recovery(page, fixture)
    await page.locator("#tune").click()
    await page.locator("#quality .accent").click()
    await expect(stats).to_contain_text("2160p")
    await expect(stats).to_contain_text("AV1")
    await end_session(page, fixture)
    assert not errors, errors
    await page.close()
    print("Bitrate menus, 120 fps, stall recovery, persistent settings and 4K passed", flush=True)


async def check_sharp_picture(browser, url, fixture):
    """On a GPU the canvas has the display's own pixels. The game keeps its size."""
    page = await browser.new_page(viewport={"width": 1600, "height": 900}, device_scale_factor=2)
    page.set_default_timeout(9000)
    errors = []
    page.on("pageerror", lambda err: errors.append(err.message))
    await page.add_init_script("""const original = HTMLCanvasElement.prototype.getContext
      HTMLCanvasElement.prototype.getContext = function(kind, ...rest) {
        return kind === 'webgl' ? {getExtension() {}} : original.call(this, kind, ...rest)
      }
      const supported = VideoDecoder.isConfigSupported.bind(VideoDecoder)
      VideoDecoder.isConfigSupported = async config => config.codec.endsWith('.10')
        ? {supported:false} : supported(config)""")
    await page.goto(url)
    await page.locator("#settings").click()
    await page.locator("[name=height]").select_option("1080")
    await page.locator("#quality .accent").click()
    await page.locator("#play").click()
    stats, canvas = page.locator("#stats"), page.locator("canvas")
    await expect(stats).to_contain_text("1080p")
    assert fixture.streams[-1]["codec"] == "av1"  # This decoder only takes 8 bits.
    shown = await canvas.evaluate("c => Math.round(c.clientHeight * devicePixelRatio)")
    assert shown > 1080
    await expect(canvas).to_have_js_property("height", shown)
    await expect(page.locator("#pictureScale")).to_contain_text("Upscaled to")
    await expect(page.locator("#pinnedScale")).to_have_js_property("hidden", False)
    await expect(canvas).to_have_js_property("width", round(shown * 16 / 9))
    assert await canvas.evaluate("c => c.getContext('2d').imageSmoothingQuality") == "high"
    bounds = await canvas.bounding_box()
    fixture.clicked.clear()
    await canvas.click(position={"x": bounds["width"] * 0.75, "y": bounds["height"] * 0.25})
    await asyncio.wait_for(fixture.clicked.wait(), timeout=2)
    x, y = next(data for data in reversed(fixture.inputs) if data[0] == "point")[1:3]
    assert abs(x - 1440) <= 2 and abs(y - 270) <= 2, (x, y)
    # At 2x display scale, a 960 pixel wide box exactly matches the video.
    await page.set_viewport_size({"width": 960, "height": 720})
    await expect(page.locator("#pictureScale")).to_contain_text("Pixel match at 1920 \xd7 1080")
    await expect(page.locator("#pinnedScale")).to_have_js_property("hidden", True)
    # A window smaller than the stream leaves the reduction to the browser.
    await page.set_viewport_size({"width": 700, "height": 500})
    await expect(canvas).to_have_js_property("height", 1080)
    await expect(page.locator("#pictureScale")).to_contain_text("Downscaled to")
    await expect(page.locator("#pinnedScale")).to_have_js_property("hidden", True)
    await expect(stats).to_contain_text("1080p")
    await end_session(page, fixture)
    assert not errors, errors
    await page.close()
    print("Display-sized drawing, 8-bit AV1 and pointer positions passed", flush=True)


async def check_cpu_recovery(page, fixture):
    # A 4K desktop falls back to 1080p video without moving the click targets.
    fixture.inputs.clear()
    fixture.clicked.clear()
    with patch.object(gamecast, "video", side_effect=gamecast.EncoderUnavailable()) as hardware:
        await page.locator("#resume").click()
        await expect(page.locator("#stats")).to_contain_text("H.264 CPU")
        assert hardware.await_count == 2
        canvas = page.locator("canvas")
        assert await canvas.evaluate("c => [c.width, c.height]") == [1920, 1080]
        bounds = await canvas.bounding_box()
        await canvas.click(position={"x": bounds["width"] * 0.75, "y": bounds["height"] * 0.25})
        await asyncio.wait_for(fixture.clicked.wait(), timeout=2)
        points = [data for data in fixture.inputs if data[0] == "point"]
        _, x, y, dx, dy = points[-1]
        assert (dx, dy) == (0, 0)
        assert abs(x - 2880) <= 3 and abs(y - 540) <= 3, points
        # Changing just the mouse mode must not retry the GPU or interrupt playback.
        viewer = fixture.viewer
        await page.locator("#tune").click()
        await expect(page.locator("[name=mouse]")).to_have_value("auto")
        await page.locator("[name=mouse]").select_option("menu")
        for width, height in ((320, 620), (390, 790), (1280, 800)):
            await page.set_viewport_size({"width": width, "height": height})
            assert await page.locator("#quality").evaluate("el => el.scrollWidth <= el.clientWidth")
        await page.locator("#quality .accent").click()
        fixture.clicked.clear()
        await canvas.tap(position={"x": bounds["width"] * 0.25, "y": bounds["height"] * 0.75})
        await asyncio.wait_for(fixture.clicked.wait(), timeout=2)
        _, x, y = [data for data in fixture.inputs if data[0] == "point"][-1]
        assert abs(x - 960) <= 3 and abs(y - 1620) <= 3, (x, y)
        assert hardware.await_count == 2 and fixture.viewer is viewer
    print("CPU recovery and 4K mouse and touch coordinates passed", flush=True)


async def check_keyboards(browser, url, fixture):
    page = await browser.new_page()
    page.set_default_timeout(9000)
    errors = []
    page.on("pageerror", lambda err: errors.append(err.message))
    # Exercise the browser's layout API without changing the test machine's keyboard.
    await page.add_init_script("""Object.defineProperty(navigator, 'keyboard', {value:{
      getLayoutMap: async () => new Map([...'azertyuiop'].map((key, i) => ['Key'+'QWERTYUIOP'[i], key]))
    }})""")
    await page.goto(url)
    await page.locator("#play").click()
    await expect(page.locator("#connecting")).to_be_hidden()
    await page.locator("#keys").click()
    layout = page.locator("#layout")
    await expect(layout).to_have_value("auto")
    await expect(layout.locator("option:checked")).to_contain_text("AZERTY")
    await expect(page.locator('[data-code="KeyQ"]')).to_have_text("a")
    for width in (320, 390, 768, 1280):
        await page.set_viewport_size({"width": width, "height": 750})
        assert await page.locator("#keyboard").evaluate("el => el.scrollWidth <= el.clientWidth")
    fixture.inputs.clear()
    await page.locator("#keyRows .key-row:last-child").get_by_text("@", exact=True).click()
    await page.locator("[data-code=Shift]").click()
    await expect(page.locator("[data-code=KeyQ]")).to_have_text("A")
    await layout.select_option("de")
    await expect(page.locator("[data-code=KeyY]")).to_have_text("z")
    await expect(page.locator("canvas")).to_be_focused()
    await page.keyboard.down("KeyY")
    await page.keyboard.down("KeyY")
    await page.keyboard.up("KeyY")
    await page.locator("#leave").click()
    await expect(page.locator("#now")).to_be_visible()
    await page.reload()
    await page.locator("#settings").click()
    await expect(page.locator("[name=layout]")).to_have_value("de")
    assert [event for event in fixture.inputs if event[0] == "key"] == [
        ["key", "AltRight", True],
        ["key", "Digit0", True],
        ["key", "Digit0", False],
        ["key", "AltRight", False],
        ["key", "KeyY", True],
        ["key", "KeyY", False],
    ]
    assert ["layout", "de"] in fixture.inputs
    await page.locator("[name=layout]").select_option("us:dvorak")
    await page.locator("#quality .accent").click()
    await page.locator("#resume").click()
    await expect(page.locator("#connecting")).to_be_hidden()
    await page.locator("#keys").click()
    await expect(layout).to_have_value("us:dvorak")
    await expect(page.locator("[data-code=KeyW]")).to_have_text(",")
    # Polish and US have identical unshifted positions. Windows may synthesize
    # a left Control as part of the AltGr sequence.
    await page.evaluate("""() => {
      navigator.keyboard.getLayoutMap = async () =>
        new Map([...'qwertyuiop'].map(key => ['Key' + key.toUpperCase(), key]))
    }""")
    await layout.select_option("auto")
    await expect(layout.locator("option:checked")).to_contain_text("QWERTY")
    canvas = page.locator("canvas")
    await page.keyboard.down("ControlLeft")
    await canvas.dispatch_event("keydown", {"code": "AltRight", "key": "AltGraph", "bubbles": True})
    for event in ("keydown", "keyup"):
        await canvas.dispatch_event(event, {"code": "KeyE", "key": "ę", "bubbles": True})
    await canvas.dispatch_event("keyup", {"code": "AltRight", "key": "AltGraph", "bubbles": True})
    await page.keyboard.up("ControlLeft")
    await expect(layout.locator("option:checked")).to_contain_text("Polish")

    # A different input language can become active without a layoutchange
    # event. Keep the current map until the held movement key is released.
    await page.keyboard.down("ArrowUp")
    for event in ("keydown", "keyup"):
        await canvas.dispatch_event(event, {"code": "KeyY", "key": "z", "bubbles": True})
    await expect(layout.locator("option:checked")).to_contain_text("Polish")
    await page.keyboard.up("ArrowUp")
    for event in ("keydown", "keyup"):
        await canvas.dispatch_event(event, {"code": "KeyY", "key": "z", "bubbles": True})
    await expect(layout.locator("option:checked")).to_contain_text("QWERTZ")

    await layout.select_option("us")
    await page.evaluate("() => { navigator.keyboard.getLayoutMap = async () => { throw Error('denied') } }")
    await layout.select_option("auto")
    for event in ("keydown", "keyup"):
        await canvas.dispatch_event(event, {"code": "KeyQ", "key": "a", "bubbles": True})
    await expect(layout.locator("option:checked")).to_contain_text("AZERTY")
    await page.locator("#hideKeys").click()
    await expect(page.locator("canvas")).to_be_focused()
    await end_session(page, fixture)
    assert ["layout", "us:dvorak"] in fixture.inputs
    assert ["layout", "fr"] in fixture.inputs
    i = fixture.inputs.index(["layout", "pl"])
    assert fixture.inputs[i - 2 : i + 5] == [
        ["key", "ControlLeft", False],
        ["key", "AltRight", True],
        ["layout", "pl"],
        ["key", "AltRight", True],
        ["key", "KeyE", True],
        ["key", "KeyE", False],
        ["key", "AltRight", False],
    ]
    assert not errors, errors
    await page.close()
    print("Automatic and manual layouts, AltGr, held keys, touch keyboard and resume passed", flush=True)


async def check_sign_in(browser, url, fixture):
    page = await browser.new_page()
    page.set_default_timeout(9000)
    requests = []

    async def intercept(route):
        requests.append((route.request.url, route.request.headers))
        await route.fulfill(content_type="text/html", body="<title>Sign-in fixture</title>")

    # Keep all sign-in tests offline. No account or real device code is involved.
    await page.context.route("https://**/*", intercept)
    await page.goto(url)
    await page.locator(".platform[data-id=prism]").click()
    await expect(page.locator("#connecting")).to_be_hidden()
    await expect(page.locator("#microsoft")).to_be_visible()
    await expect(page.locator("#signInHelp")).to_be_hidden()
    await page.locator("#full").click()
    await expect(page.locator("#player:fullscreen")).to_be_visible()
    await page.locator("canvas").click()
    await expect(page.locator("#signInHelp a")).to_be_focused()
    assert not requests
    await page.locator("#signInHelp button").click()
    await expect(page.locator("canvas")).to_be_focused()
    await page.evaluate("document.exitFullscreen()")
    await page.locator("canvas").click()
    await expect(page.locator("#signInHelp")).to_be_visible()
    for width in (320, 390, 421, 680, 768, 1024, 1051, 1440):
        await page.set_viewport_size({"width": width, "height": 800})
        for selector in (".bar", "#signInHelp"):
            assert await page.locator(selector).evaluate("el => el.scrollWidth <= el.clientWidth"), width
    for selector in ("#signInHelp a", "#microsoft"):
        async with page.context.expect_page() as opened:
            await page.locator(selector).click()
        tab = await opened.value
        await expect(tab).to_have_title("Sign-in fixture")
        assert await tab.evaluate("!window.opener && !document.referrer")
        link, headers = requests[-1]
        assert link == "https://www.microsoft.com/link"
        assert "referer" not in headers and "authorization" not in headers
        await tab.close()
        await expect(page.locator("#signInHelp")).to_be_hidden()
        await expect(page.locator("#player")).to_be_visible()
    # Simulate a browser suspending the background decoder while the user
    # signs in. The session must survive and resume without another click.
    await expect(page.locator("#stats")).to_contain_text("fps")
    previous = fixture.current()
    old_viewer = fixture.viewer
    await page.evaluate("""() => {
      Object.defineProperty(document, 'hidden', {configurable:true, value:true})
      document.dispatchEvent(new Event('visibilitychange'))
    }""")
    await old_viewer.close(code=1013, message=b"Playback stalled")
    await expect(page.locator("#stats")).to_have_text("")
    await page.evaluate("""() => {
      delete document.hidden
      document.dispatchEvent(new Event('visibilitychange'))
    }""")
    await expect(page.locator("#stats")).to_contain_text("fps", timeout=9000)
    assert fixture.current() is previous and fixture.viewer is not old_viewer
    await page.locator("#leave").click()
    await page.reload()
    await page.locator("#resume").click()
    await expect(page.locator("#stats")).to_contain_text("fps", timeout=9000)
    assert fixture.current() is previous
    await expect(page.locator("#microsoft")).to_be_visible()
    await expect(page.locator("#signInHelp")).to_be_hidden()
    await end_session(page, fixture)
    await page.close()
    print(
        "Prism sign-in, fullscreen, narrow screens, private tabs and background resume passed", flush=True
    )


async def check_vm_opening(browser, url):
    """An abandoned VM launch must release its speculative decoder and audio."""
    page = await browser.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(error.message))

    async def wait(condition):
        async with asyncio.timeout(2):
            while not await page.evaluate(condition):
                await page.wait_for_timeout(20)

    try:
        await page.goto(url)
        await page.evaluate("""async () => {
            const player = await import('/player.js')
            const options = {virtual:true, height:1080, fps:120, quality:'balanced',
              rates:{120:{balanced:40}}}
            const contexts = window.contexts = [], decoders = window.decoders = []
            window.VideoDecoder = class extends VideoDecoder {
              constructor(...args) { super(...args); decoders.push(this) }
            }
            // Play can arrive before a browser finishes suspending the context
            // allocated during Keep ready. Force that ordering deterministically.
            let finish
            window.AudioContext = class extends AudioContext {
              constructor(...args) { super(...args); contexts.push(this) }
              suspend() {
                return new Promise(resolve => { finish = () => super.suspend().then(resolve) })
              }
            }
            await player.preferredCodec(options, 'range')
            await player.prepare('Vector Range', options, 'range')
            await finish()
        }""")
        await wait("contexts[0].state === 'running'")
        await page.evaluate("""async () => {
            const player = await import('/player.js')
            if (await player.claim('expired', {ticket:'stale'}).then(() => true, () => false))
              throw Error('An expired VM claim succeeded')
            player.leave()
            await player.prepare('Slipstream', {virtual:true, height:1080, fps:120, quality:'balanced',
              rates:{120:{balanced:20}}}, 'slipstream')
            player.leave()
        }""")
        await wait("""contexts.length === 1 && contexts[0].state === 'closed' &&
            decoders.length === 1 && decoders[0].state === 'closed'""")
        assert not errors, errors
    finally:
        await page.close()


async def check_frame_pacing(browser, url):
    """Use a manual clock to expose overwrites and decoder cleanup deterministically."""
    page = await browser.new_page()
    try:
        await page.goto(url)
        events = await page.evaluate("""async () => {
          const {paceFrames} = await import('/player.js')
          const events = [], ticks = new Map(), timers = new Map()
          let now = 0, id = 0
          performance.now = () => now
          window.requestAnimationFrame = f => { ticks.set(++id, f); return id }
          window.cancelAnimationFrame = key => ticks.delete(key)
          window.setTimeout = (f, delay) => { timers.set(++id, f); events.push(delay); return id }
          window.clearTimeout = key => timers.delete(key)
          function step(queue) {
            const [key, run] = queue.entries().next().value
            queue.delete(key)
            run()
          }
          function test(hz) {
            const pacer = paceFrames(120, frame => events.push('draw ' + frame.n))
            const output = n => pacer.output({n, close:() => events.push('close ' + n)})
            output(1)
            for (let i=0; i<50; i++) {
              now += 1000 / hz
              step(ticks)
            }
            output(2)
            output(3)
            if (timers.size) {
              step(ticks)
              step(timers)
              output(4)
              step(timers)
              output(5)
              output(6)
            }
            pacer.stop()
            events.push([ticks.size, timers.size])
          }
          test(120)
          test(60)
          return events
        }""")
        assert events == [
            "draw 1",
            "draw 2",
            3,
            0,
            "draw 3",
            3,
            "draw 4",
            3,
            "draw 5",
            3,
            "close 6",
            [0, 0],
            "draw 1",
            "draw 2",
            "draw 3",
            [0, 0],
        ], events
    finally:
        await page.close()


async def check_fast_audio(browser, url):
    """Simulate a 60 ms opening hold followed by evenly delivered PCM."""
    page = await browser.new_page()
    try:
        await page.goto(url)
        result = await page.evaluate("""async () => {
          const audio = await import('/audio.js')
          let now = 0, rows
          window.AudioContext = class {
            state = 'running'
            get currentTime() { return now }
            createBuffer() {
              const samples = new Float32Array(480)
              return {duration:.01, getChannelData:() => samples}
            }
            createBufferSource() {
              return {playbackRate:{value:1}, connect(){}, stop(){}, start(t) {
                rows.push({delay:t-now, speed:this.playbackRate.value})
              }}
            }
            async close() {}
          }
          function play(fast, hold) {
            rows = []
            audio.enable()
            audio.connect(() => {}, false, fast)
            const data = new Int16Array(961).fill(6000)
            now = 0
            for (let i=0; i<800; i++) {
              now = Math.max(now, .01 + i*.01 + (i===20 ? hold : 0))
              audio.receive(data.buffer, false)
            }
            audio.close()
            return [rows.length, Math.round(rows.at(-1).delay * 1000),
              Math.max(...rows.map(r => r.speed))]
          }
          return [play(true, .06), play(false, .06), play(true, 0)]
        }""")
        assert result == [[800, 25, 1.015], [800, 75, 1], [800, 15, 1]], result
    finally:
        await page.close()


async def check_fast_desktop(browser, url, fixture):
    """Simulate client limits deterministically. Real capture runs separately."""
    page = await browser.new_page(viewport={"width": 1280, "height": 800})
    page.set_default_timeout(6500)
    errors = []
    page.on("pageerror", lambda err: errors.append(err.name))
    await page.add_init_script("""window.probes = []
        // This test controls the time in the decoder. Scaling a fake 16px
        // frame in software can take long enough to trip the canvas limit.
        const paint = CanvasRenderingContext2D.prototype.drawImage
        CanvasRenderingContext2D.prototype.drawImage = function(frame, ...args) {
          if (frame instanceof VideoFrame && frame.codedWidth === 16) return
          return paint.call(this, frame, ...args)
        }
        window.VideoDecoder = class {
          static async isConfigSupported({codec, codedWidth, codedHeight}) {
            probes.push([codec, codedWidth, codedHeight])
            const blocked = (window.noAV1 && codec.startsWith('av01')) ||
              (window.eightBit && codec.endsWith('.10'))
            return {supported: !blocked}
          }
          constructor(cb) { this.cb = cb }
          configure(c) { this.c = c; this.state = 'configured' }
          close() { this.state = 'closed' }
          decode({timestamp}) {
            if (window.fail) { window.fail = false; this.cb.error(); return }
            const {codedWidth, codedHeight} = this.c
            const deliver = () => {
              if (this.state === 'closed') return
              this.cb.output(new VideoFrame(new Uint8Array(16 * 16 * 4), {
                format:"RGBA", codedWidth:16, codedHeight:16,
                timestamp, displayWidth:codedWidth, displayHeight:codedHeight
              }))
            }
            if (!window.localDelay) return deliver()
            setTimeout(deliver, window.localDelay)
          }
        }""")

    async def pictures(ws, *args, **kwargs):
        # This slow source alone must not lower the decoder's target.
        for i in range(1, 200):
            await ws.send_bytes(b"\x01" + i.to_bytes(4, "little") + b"dummy")
            await asyncio.sleep(0.09)

    select = page.locator("[name=fps]")
    confirm = page.locator("#quality .accent")
    mode = page.locator("#streamMode")
    try:
        with patch.object(session, "capture", pictures):
            await page.goto(url)
            await page.locator("#settings").click()
            await select.select_option("120")
            await page.locator("[name=height]").select_option("1440")
            await expect(select).to_have_value("60")
            await select.select_option("120")
            await expect(page.locator("#rateHint")).to_contain_text("AV1")
            await confirm.click()
            await page.reload()
            await page.locator("#play").click()
            await expect(mode).to_contain_text("1440p · AV1 · 120 fps target")
            previous = fixture.current()
            assert previous["fps"] == 60
            assert fixture.streams[-1] == {
                "fps": 120,
                "codec": AV1_DEEP,
                "quality": "balanced",
                "fast": "1",
            }
            assert await page.evaluate("probes.at(-1)") == ["av01.0.13H.10", 2560, 1440]
            await page.wait_for_timeout(3250)
            await expect(mode).to_contain_text("1440p · AV1 · 120 fps target")
            # Each output now takes several frame intervals. At this
            # source rate only one picture is in the decoder at a time.
            await page.evaluate("window.localDelay = 45")
            await expect(mode).to_contain_text("1440p · AV1 · 60 fps target", timeout=7000)
            await page.evaluate("window.localDelay = 0")
            assert fixture.streams[-1]["fps"] == 60 and "fast" not in fixture.streams[-1]
            assert fixture.current() is previous
            assert await page.evaluate("localStorage.getItem('virtax-fps')") is None
            await page.locator("#metrics").click()
            await page.locator("#restore").click()
            await expect(mode).to_contain_text("1440p · AV1 · 120 fps target")
            await page.evaluate("window.fail = true")
            await expect(mode).to_contain_text("1440p · AV1 · 60 fps target")
            assert fixture.current() is previous
            await page.locator("#leave").click()
            await expect(page.locator("#now")).to_be_visible()
            previous.pop("fastDesktop")
            await page.reload()
            # An older desktop still allows ordinary tuning. The library
            # can save the new default, but it cannot apply it on Resume.
            await page.locator("#settings").click()
            await expect(select).to_have_value("120")
            await expect(page.locator("#applyHint")).to_contain_text("next host desktop")
            await select.select_option("60")
            await expect(page.locator("#applyHint")).to_contain_text("apply on Resume")
            await select.select_option("120")
            await confirm.click()
            await expect(page.locator("#toast")).to_have_text("Saved for the next host desktop")
            await page.locator("#resume").click()
            await expect(page.locator("#metrics")).to_be_visible()
            assert fixture.streams[-1]["fps"] == 60 and "fast" not in fixture.streams[-1]
            await page.locator("#tune").click()
            await expect(select.locator('[value="120"]')).to_have_count(0)
            await page.locator("#quality .close").click()
            await end_session(page, fixture)
            await page.locator("#settings").click()
            await page.locator("[name=height]").select_option("2160")
            await expect(select).to_have_value("30")
            await select.select_option("60")
            await confirm.click()
            await page.evaluate("window.eightBit = true")
            await page.locator("#play").click()
            await expect(mode).to_contain_text("2160p · AV1 · 60 fps target")
            assert await page.evaluate("probes.slice(-2)") == [
                ["av01.0.13H.10", 3840, 2160],
                ["av01.0.13H.08", 3840, 2160],
            ]
            assert fixture.streams[-1] == {
                "fps": 60,
                "codec": "av1",
                "quality": "balanced",
                "fast": "1",
            }
            await end_session(page, fixture)
            await page.evaluate("window.noAV1 = true")
            await page.locator("#play").click()
            await expect(mode).to_contain_text("2160p · H.264 · 30 fps target")
            assert fixture.streams[-1] == {"fps": 30, "codec": "h264", "quality": "balanced"}
            await page.locator("#tune").click()
            await expect(select.locator('[value="60"]')).to_have_count(0)
            await page.locator("#quality .close").click()
            await end_session(page, fixture)
            assert not errors, errors
    finally:
        await page.close()


async def run(path):
    write(
        path / "library.json",
        {
            "apps": [
                {"id": "steam", "kind": "launcher", "name": "Steam", "command": ["/bin/true"]},
                {"id": "prism", "kind": "launcher", "name": "Prism Launcher", "command": ["/bin/true"]},
                {"id": "range", "name": "Vector Range", "command": ["/bin/true"]},
            ]
        },
    )
    lib = Library(path / "library.json", path / "state.json")
    fixture = Fixture()
    token = secrets.token_urlsafe(32)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        app = server.application(port, token, library=lib, sessions=fixture)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        await web.SockSite(runner, sock).start()
        try:
            async with async_playwright() as pw:
                browser = await pw.chromium.launch()
                url = f"http://127.0.0.1:{port}/#{token}"
                await check_vm_opening(browser, url)
                with patch.object(server, "bridge", fixture.bridge):
                    for codec in ("av1", "h264"):
                        fixture.inputs.clear()
                        await check(browser, url, fixture, codec)
                    await check_fast_desktop(browser, url, fixture)
                    await check_frame_pacing(browser, url)
                    await check_fast_audio(browser, url)
                    await check_quality(browser, url, fixture)
                    await check_sharp_picture(browser, url, fixture)
                    await check_keyboards(browser, url, fixture)
                    await check_sign_in(browser, url, fixture)
                await browser.close()
        finally:
            await runner.cleanup()


if __name__ == "__main__":
    with (
        tempfile.TemporaryDirectory() as directory,
        patch.object(gamecast, "capture_args", pattern),
    ):
        asyncio.run(run(Path(directory)))
