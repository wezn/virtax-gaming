"""Browser tests for timeouts, uncertain acknowledgements and out-of-order control updates."""

import argparse
import json
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from serve.game import ROOT
from tools.prove import ensure
from tools.walkthrough import action, click, studio

# Faults affect only a disposable browser on loopback. The original game request
# reaches the real studio. An artificial clock jump avoids waiting two minutes.
FAULTS = """
(() => {
  const send = window.fetch.bind(window)
  const clock = Date.now.bind(Date)
  const timeout = AbortSignal.timeout.bind(AbortSignal)
  const test = window.faults = {offset:0, joins:0, moves:0, holdJoin:location.pathname === "/play"}
  window.WebSocket = class extends WebSocket {
    constructor(...args) {
      super(...args)
      const frames = []
      this.addEventListener('message', event => {
        if (location.pathname === '/wall' && typeof event.data === 'string')
            document.documentElement.dataset.scene = JSON.parse(event.data).room ? 'grid' : 'other'
        if (!test.holdFrames) return
        event.stopImmediatePropagation()
        frames.push(event.data)
        test.releaseFrames = () => {
          test.holdFrames = false
          for (const data of frames.splice(0)) this.dispatchEvent(new MessageEvent('message', {data}))
        }
      })
    }
  }
  Date.now = () => clock() + test.offset
  AbortSignal.timeout = (ms) => timeout(test.holdJoin && ms === 12000 ? 100 : ms)
  window.fetch = async (path, options) => {
    if (path === '/api/join' && ++test.joins === 1 && test.holdJoin) {
      test.holdJoin = false
      return new Promise((resolve,reject) => {
        if (!options.signal) return reject(new Error('No deadline'))
        options.signal.addEventListener('abort', () => {
          test.timedOut = true
          reject(options.signal.reason)
        })
      })
    }
    if (path === '/api/action' && JSON.parse(options.body).op === 'move') {
      test.moves++
      if (test.holdAck) {
        const response = await send(path, options)
        await new Promise(resolve => {test.releaseAck = resolve})
        test.holdAck = false
        return response
      }
      if (test.delayMove) {
        test.delayMove = false
        await new Promise(resolve => {
          test.releaseMove = resolve
          document.documentElement.dataset.move = 'held'
        })
      }
      if (test.suspend) {
        test.suspend = false
        const response = await send(path, options)
        test.accepted = response.ok
        test.offset = 130000
        throw new TypeError('Lost response')
      }
    }
    if (path === '/api/state' && test.holdState) {
      test.holdState = false
      const result = await send(path, options)
      await new Promise(resolve => {
        test.release = resolve
        document.documentElement.dataset.refresh = 'held'
      })
      document.documentElement.dataset.refresh = 'released'
      return result
    }
    return send(path,options)
  }
})()
"""


def check(browser, out):
    out.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory(dir=out) as private,
        studio(
            out / "studio.log",
            True,
            fast=True,
            state_dir=Path(private),
            options=("--seats", "1"),
            game=ROOT / ".build/startrail",
        ) as (cli, _),
    ):
        errors = []
        admin = browser.new_page()
        player = browser.new_page()
        wall = browser.new_page()
        for p in (admin, player, wall):
            p.set_default_timeout(15000)
            p.add_init_script(FAULTS)
            p.on("pageerror", lambda err: errors.append(err.name))
        admin.goto(cli("link"))
        admin.wait_for_selector('[data-do="share"]:enabled')
        wall.goto(cli("wall"))
        wall.wait_for_selector(".solo canvas[data-painted]")
        wall.evaluate("""() => {
            const decode = HTMLImageElement.prototype.decode
            HTMLImageElement.prototype.decode = async function() {
                if (window.holdPicture) {
                    window.holdPicture = false
                    await new Promise(resolve => {
                        document.documentElement.dataset.picture = 'pending'
                        window.releasePicture = () => {
                            delete document.documentElement.dataset.picture
                            resolve()
                        }
                    })
                }
                return decode.call(this)
            }
            window.holdPicture = true
            window.blanks = 0
            new MutationObserver(() => {
                if (document.querySelector('.comparison')) window.sawTakeover = true
                for (const img of document.querySelectorAll('canvas[data-frame]'))
                    if (!img.dataset.painted || img.width !== 1280 || img.height !== 720) window.blanks++
            }).observe(document.querySelector('#main'), {subtree:true,childList:true})
        }""")
        invitation = cli("share")
        expect(wall.locator("html")).to_have_attribute("data-picture", "pending")
        expect(wall.locator(".solo canvas[data-painted]")).to_be_visible()
        click(admin, "access")
        admin.evaluate("window.faults.holdState = true")
        click(admin, "pause")
        expect(admin.locator("html")).to_have_attribute("data-refresh", "held")
        panel = admin.locator(".roomControls")
        expect(panel).to_contain_text("New arrivals paused")
        cli("resume")
        expect(panel).to_contain_text("Open on this computer")
        admin.evaluate("window.faults.release()")
        expect(admin.locator("html")).to_have_attribute("data-refresh", "released")
        # Wait until the response handler has also run, then check the manual refresh.
        admin.evaluate("new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))")
        expect(panel).to_contain_text("Open on this computer")
        click(admin, "close")
        click(admin, "access")
        expect(panel).to_contain_text("Open on this computer")
        click(admin, "close")

        player.goto(invitation)
        player.wait_for_selector('[data-do="move"]:enabled')
        wall.evaluate("window.releasePicture()")
        expect(wall.locator(".tiles .score").last).to_contain_text("Nova")
        expect(wall.locator(".tiles canvas[data-frame][data-painted]")).to_have_count(2)
        ensure(
            player.evaluate("window.faults.joins===2 && window.faults.timedOut"),
            "Join deadline not enforced",
        )
        player.evaluate("window.faults.suspend = true")
        click(player, "move")
        expect(player.locator("#toast")).to_contain_text("Could not confirm")
        ensure(
            player.evaluate("window.faults.moves===1 && window.faults.accepted"), "Repeated stale action"
        )
        expect(player.locator(".padInfo")).to_contain_text("Move 1")
        player.evaluate("window.faults.offset = 0; window.faults.holdAck = true")
        click(player, "move")
        expect(player.locator(".padInfo")).to_contain_text("Move 2")
        button = player.locator('[data-do="move"]').first
        player.wait_for_function("!!window.faults.releaseAck")
        expect(button).to_be_disabled()
        player.keyboard.press("1")
        ensure(player.evaluate("window.faults.moves === 2"), "Sent another move before acknowledgement")
        player.evaluate("window.faults.releaseAck()")
        expect(button).to_be_enabled()
        state = json.loads(cli("status"))
        ensure(
            state["room"]["joined"] == 1 and state["room"]["seats"][0]["game"]["tick"] == 2,
            "Unintended duplicate admission or input",
        )
        # A duplicate of this browser tab resumes the same turn. A new input
        # must invalidate a note that referred to the preceding position.
        with player.expect_popup() as opened:
            player.evaluate("window.open('/play', '_blank')")
        other = opened.value
        other.on("pageerror", lambda err: errors.append(err.name))
        expect(other.locator(".padInfo")).to_contain_text("Move 2")
        click(player, "report-note")
        player.fill("#message", "Check my earlier turn")
        action(other, "retry")
        expect(player.locator("#inboxMessage")).to_contain_text("changed in another tab")
        expect(player.locator('[data-do="report"]')).to_be_disabled()
        click(player, "close")
        expect(player.locator(".padInfo")).to_contain_text("Move 0")
        player.evaluate("window.faults.holdFrames = true")
        action(player, "move", key="2")
        player.wait_for_function("!!window.faults.releaseFrames")
        expect(other.locator(".padInfo")).to_contain_text("Move 1")
        expect(button).to_be_disabled()
        player.keyboard.press("1")
        ensure(player.evaluate("window.faults.moves === 3"), "Sent another move against stale pixels")
        player.evaluate("window.faults.releaseFrames()")
        expect(player.locator(".padInfo")).to_contain_text("Move 1")
        expect(button).to_be_enabled()
        click(player, "report-note")
        expect(player.locator("#message")).to_have_value("Check my earlier turn")
        player.fill("#message", "Checked the new turn")
        action(player, "report")
        other.close()
        action(admin, "take")
        wall.evaluate("window.holdPicture = true")
        action(admin, "present")
        expect(wall.locator("html")).to_have_attribute("data-picture", "pending")
        expect(wall.locator(".tiles .score").last).to_contain_text("Nova")
        wall.evaluate("window.releasePicture()")
        expect(wall.locator(".comparison canvas[data-frame][data-painted]")).to_have_count(2)
        action(admin, "present")
        expect(wall.locator(".tiles .score").last).to_contain_text("Nova")
        # Withdraw a second takeover while the browser is still decoding it.
        wall.evaluate("window.holdPicture = true; window.sawTakeover = false")
        action(admin, "present")
        expect(wall.locator("html")).to_have_attribute("data-picture", "pending")
        action(admin, "present")
        expect(wall.locator("html")).to_have_attribute("data-scene", "grid")
        grid = wall.locator(".tiles").element_handle()
        wall.evaluate("window.releasePicture()")
        grid.wait_for_element_state("hidden")
        expect(wall.locator(".tiles .score").last).to_contain_text("Nova")
        ensure(not wall.evaluate("window.sawTakeover"), "A cancelled takeover flashed on stream")
        ensure(not wall.evaluate("window.blanks"), "A stream scene contained undecoded game monitors")
        wall.close()
        second = browser.new_page()
        second.on("pageerror", lambda err: errors.append(err.name))
        second.goto(cli("link"))
        second.wait_for_selector('[data-do="back"]:enabled')
        admin.evaluate("window.faults.delayMove = true")
        click(admin, "move")
        expect(admin.locator("html")).to_have_attribute("data-move", "held")
        action(second, "back")
        with admin.expect_response(lambda r: r.url.endswith("/api/action")) as response:
            admin.evaluate("window.faults.releaseMove()")
        ensure(response.value.status == 409, "An old takeover move reached the source")
        expect(admin.locator("#toast")).to_contain_text("source changed")
        current = json.loads(cli("status"))
        ensure(current["source"]["sha"] == state["source"]["sha"], "Creator source changed")
        ensure(current["room"]["reports"][0]["note"] == "Checked the new turn", "Wrong draft sent")
        second.close()
        ensure(not errors, "Browser exceptions during a delayed reply")
        admin.close()
        player.close()
        print("Stalled join, late control response and suspended browser input verified.", flush=True)
        print("Move controls waited for both the acknowledgement and the next picture.", flush=True)
        print("Stale feedback and delayed takeover input rejected across tabs.", flush=True)
        print("OBS waited for all monitors and caught up through a delayed scene change.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / ".build/delivery")
    parser.add_argument("--browser", choices=("chromium", "firefox", "webkit"), default="chromium")
    args = parser.parse_args()
    with sync_playwright() as pw:
        browser = getattr(pw, args.browser).launch()
        try:
            check(browser, args.out.resolve())
        finally:
            browser.close()
