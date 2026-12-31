"""Drive two fingers and a simulated standard gamepad against the real guests."""

import asyncio

from playwright.async_api import expect

from tools.launcher.vm_test import library, wait_for

PAD = """{
  const pad = window.pad = {connected:true,index:0,mapping:'standard',
    axes:[0,0,0,0],buttons:Array.from({length:17},()=>({pressed:false}))}
  Object.defineProperty(navigator,'getGamepads',{value:()=>[pad]})
  const original = WebSocket.prototype.send
  window.inputs = []
  // A score change alone won't catch a first hit lost while the guest
  // recorder is waking up. Require actual stereo samples at the player.
  window.heardHit = false
  const start = AudioBufferSourceNode.prototype.start
  AudioBufferSourceNode.prototype.start = function(...args) {
    const result = start.apply(this, args)
    if (this.buffer?.numberOfChannels === 2 && [0,1].every(ch =>
      this.buffer.getChannelData(ch).some(sample => Math.abs(sample) > .025))) {
      window.heardHit = true
    }
    return result
  }
  WebSocket.prototype.send = function(text) {
    if (typeof text === 'string' && text.startsWith('[')) {
      const event = JSON.parse(text)
      if (['move','key','button','release'].includes(event[0])) inputs.push(event.slice(0,3))
    }
    return original.call(this,text)
  }
}"""


async def wait(page, condition):
    async with asyncio.timeout(4):
        while not await page.evaluate(condition):
            await page.wait_for_timeout(30)


async def button(page, index, down):
    await page.evaluate("([n,d]) => pad.buttons[n].pressed = d", [index, down])
    await page.wait_for_timeout(100)


async def point(page, selector, dx=0, dy=0, finger=1):
    box = await page.locator(selector).bounding_box()
    assert box, selector
    return {
        "x": round(box["x"] + box["width"] / 2 + dx),
        "y": round(box["y"] + box["height"] / 2 + dy),
        "id": finger,
    }


async def flight(page, touch):
    await button(page, 9, True)
    await button(page, 9, False)
    await expect(page.locator("#fly")).to_be_hidden()
    speed = page.locator("#speed")
    await button(page, 7, True)
    await expect(speed).to_have_class("boost")
    await page.keyboard.down("Space")
    await button(page, 7, False)
    await expect(speed).to_have_class("boost")
    await page.keyboard.up("Space")
    await expect(speed).not_to_have_class("boost")

    await touch("Start", await point(page, "#stick"))
    right = await point(page, "#stick", 26, -21)
    await touch("Move", right)
    await touch("Start", right, await point(page, "#trigger", finger=2))
    await expect(speed).to_have_class("boost")
    for direction in ("ArrowRight", "ArrowUp"):
        await wait(page, f"inputs.some(e => e[1] === '{direction}' && e[2])")
    await touch("End")
    await expect(speed).not_to_have_class("boost")
    for direction in ("ArrowRight", "ArrowUp"):
        await wait(page, f"inputs.some(e => e[1] === '{direction}' && !e[2])")
    await button(page, 7, True)
    await expect(speed).to_have_class("boost")
    await page.evaluate("pad.connected = false")
    await expect(speed).not_to_have_class("boost")


async def shooting(page, touch):
    # Inspect the first segment of the real rendered score bar.
    hit = "document.querySelector('canvas').getContext('2d').getImageData(690,75,1,1).data[1] > 165"
    # Look for the orange disc just outside both sides of the crosshair.
    # A browser move packet alone doesn't prove the Windows game aimed.
    centered = """() => {
        const c = document.querySelector('canvas')
        const ctx = c.getContext('2d')
        return [-40, 40].every(dx => {
            const [r, g] = ctx.getImageData(c.width/2 + dx, c.height/2, 1, 1).data
            return r > 140 && r > g + 40
        })
    }"""
    await wait(page, f"!({hit})")
    await wait(page, centered)
    await page.evaluate("window.heardHit = false")
    await touch("Start", await point(page, "#trigger"))
    await touch("End")
    await wait(page, hit)
    await wait(page, "window.heardHit")
    await button(page, 3, True)
    await button(page, 3, False)
    await wait(page, f"!({hit})")
    await button(page, 7, True)
    await button(page, 7, False)
    await wait(page, hit)
    await button(page, 3, True)
    await button(page, 3, False)
    await wait(page, f"!({hit})")
    await wait(page, centered)
    await page.evaluate("pad.axes[2] = .1")
    await page.wait_for_timeout(125)
    assert not await page.evaluate("inputs.some(x => x[0] === 'move')")
    await page.evaluate("pad.axes[2] = .7")
    await wait(page, "inputs.some(x => x[0] === 'move' && x[1] > 0)")
    await wait(page, f"!({centered})()")
    await page.evaluate("pad.axes[2] = 0")
    await page.wait_for_timeout(90)
    await button(page, 3, True)
    await button(page, 3, False)
    await wait(page, centered)

    async def swipe():
        await page.evaluate("inputs.length = 0")
        await touch("Start", await point(page, "canvas"))
        await touch("Move", await point(page, "canvas", -65, 45))
        await touch("End")
        await wait(page, "inputs.some(x => x[0] === 'move' && x[1] < 0 && x[2] > 0)")
        assert not await page.evaluate("inputs.some(x => x[0] === 'button')")
        return await page.evaluate("inputs.filter(x=>x[0]==='move')")

    normal = await swipe()
    await wait(page, f"!({centered})()")
    # Simulate the smaller backing surface of a scaled video without
    # changing the screen layout or the game inside the VM.
    await page.evaluate("""() => {
        Object.defineProperty(document.querySelector('canvas'), 'width', {
            configurable:true, get:()=>640, set:()=>{}
        })
    }""")
    try:
        assert await swipe() == normal
    finally:
        await page.evaluate("delete document.querySelector('canvas').width")


async def check(game):
    async with library([game]) as (browser, url, _):
        page = await browser.new_page(
            viewport={"width": 844, "height": 390}, has_touch=True, is_mobile=True
        )
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        await page.add_init_script(PAD)
        await page.goto(url)
        await page.locator("#vmTab").tap()
        await page.locator(f'.game[data-id="{game}"] .card').tap()
        await expect(page.locator("#stats")).to_contain_text("AV1", timeout=210000)
        cdp = await page.context.new_cdp_session(page)

        async def touch(kind, *points):
            await cdp.send(
                "Input.dispatchTouchEvent", {"type": "touch" + kind, "touchPoints": list(points)}
            )
            await page.wait_for_timeout(100)

        await page.locator("#controls").tap()
        await expect(page.locator("#showTouch")).to_be_checked()
        await page.locator("#guide .accent").tap()
        await expect(page.locator("canvas")).to_be_focused()
        await page.wait_for_timeout(200)
        if game == "slipstream":
            await flight(page, touch)
        else:
            await shooting(page, touch)
        await page.locator("#full").tap()
        await page.locator("#showBar").tap()
        await page.locator("#full").tap()
        await page.set_viewport_size({"width": 375, "height": 812})
        await page.locator("#controls").tap()
        await page.locator("#showTouch").uncheck()
        await page.locator("#guide .accent").tap()
        await expect(page.locator("#touch")).to_be_hidden()
        assert not errors, errors
        print(game, "controller, touch, fullscreen and portrait controls passed")


async def controller_library():
    async with library(["range", "slipstream"]) as (browser, url, units):
        await asyncio.gather(*(vm.enable() for vm in units.values()))
        await asyncio.gather(*(wait_for(vm, "ready", 210) for vm in units.values()))
        page = await browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        await page.add_init_script(PAD)
        await page.goto(url.replace("/#", "/?view=vm#"))
        await expect(page.locator("#padHint")).to_be_visible()

        async def press(index):
            await button(page, index, True)
            await button(page, index, False)

        await press(15)
        first = page.locator(".game[data-id=range] .card")
        await expect(first).to_be_focused()
        await press(15)
        await expect(page.locator(".game[data-id=slipstream] .card")).to_be_focused()
        await press(14)
        await expect(first).to_be_focused()
        await button(page, 0, True)
        await expect(page.locator("#stats")).to_contain_text("fps", timeout=15000)
        await button(page, 0, False)
        assert not await page.evaluate("inputs.some(x => x[0]==='button' && x[2])")
        await press(4)
        await expect(page.locator("#gameChoices button")).to_be_focused()
        await press(1)
        await expect(page.locator("canvas")).to_be_focused()
        await press(4)
        await press(0)
        await expect(page.locator("#fly")).to_be_visible()
        await press(9)
        await expect(page.locator("#fly")).to_be_hidden()
        await press(8)
        await expect(page.locator("#shell")).to_be_visible()
        for vm in units.values():
            await wait_for(vm, "paused")
        assert not errors, errors
        print("Controller selection, held-button guard, switching and return to library passed")


async def run():
    for game in ("slipstream", "range"):
        await check(game)
    await controller_library()


if __name__ == "__main__":
    asyncio.run(run())
