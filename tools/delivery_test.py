"""Browser tests for timeouts, uncertain acknowledgements and out-of-order control updates."""

import argparse
import json
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from serve.game import ROOT
from tools.prove import ensure
from tools.walkthrough import click, studio

# Faults affect only a disposable browser on loopback. The original game request
# reaches the real studio. An artificial clock jump avoids waiting two minutes.
FAULTS = """
(() => {
  const send = window.fetch.bind(window)
  const clock = Date.now.bind(Date)
  const timeout = AbortSignal.timeout.bind(AbortSignal)
  const test = window.faults = {offset:0, joins:0, moves:0, holdJoin:location.pathname === "/play"}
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
        for p in (admin, player):
            p.set_default_timeout(15000)
            p.add_init_script(FAULTS)
            p.on("pageerror", lambda err: errors.append(err.name))
        admin.goto(cli("link"))
        admin.wait_for_selector('[data-do="share"]:enabled')
        invitation = cli("share")
        click(admin, "access")
        admin.evaluate("window.faults.holdState = true")
        click(admin, "pause")
        expect(admin.locator("html")).to_have_attribute("data-refresh", "held")
        panel = admin.locator(".roomControls")
        expect(panel).to_contain_text("New arrivals paused")
        cli("resume")
        expect(panel).to_contain_text("Open to chat")
        admin.evaluate("window.faults.release()")
        expect(admin.locator("html")).to_have_attribute("data-refresh", "released")
        # Wait until the response handler has also run, then check the manual refresh.
        admin.evaluate("new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))")
        expect(panel).to_contain_text("Open to chat")
        click(admin, "close")
        click(admin, "access")
        expect(panel).to_contain_text("Open to chat")
        click(admin, "close")

        player.goto(invitation)
        player.wait_for_selector('[data-do="move"]:enabled')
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
        player.evaluate("window.faults.offset = 0")
        click(player, "move")
        expect(player.locator(".padInfo")).to_contain_text("Move 2")
        state = json.loads(cli("status"))
        ensure(
            state["room"]["joined"] == 1 and state["room"]["seats"][0]["game"]["tick"] == 2,
            "Unintended duplicate admission or input",
        )
        ensure(not errors, "Browser exceptions during a delayed reply")
        admin.close()
        player.close()
        print("Stalled join, late control response and suspended browser input verified.", flush=True)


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
