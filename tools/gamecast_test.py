"""Exercise a Gamecast source with headless Chromium."""

import argparse
from pathlib import Path

from playwright.sync_api import sync_playwright

from tools.slipstream_test import distribution


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", choices=("windows", "flight"), default="windows")
    parser.add_argument("--link", type=Path)
    args = parser.parse_args()
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_default_timeout(4000)
        page.on("pageerror", lambda e: print(e.message))
        if args.source == "flight":
            page.goto(Path(".build/slipstream/link").read_text().strip())
            page.wait_for_function("flight && sequence > 12", timeout=12000)
            page.locator("button").click()
            page.wait_for_function("applied === input && applied >= 2")
            page.keyboard.down("w")
            page.wait_for_function("applied === input && applied >= 3")
            page.evaluate("window.dispatchEvent(new Event('blur'))")
            page.wait_for_function("applied === input && applied >= 4 && held.size === 0")
            page.wait_for_function("sequence > 100")
            print(page.locator("output").text_content(), "guest acknowledged", page.evaluate("applied"))
            browser.close()
            return
        page.add_init_script("""{
          window.times = []
          window.peaks = [0,0]
          window.samples = []
          const draw = CanvasRenderingContext2D.prototype.drawImage
          CanvasRenderingContext2D.prototype.drawImage = function(...args) {
            draw.apply(this,args)
            const now = performance.now()
            times.push(now)
            if (window.probe && (this.getImageData(probe.x,12,1,1).data[0]>150) === probe.white) {
              if (probe.x === 12) samples.push(now-probe.start)
              window.probe = null
            }
          }
          const play = AudioBufferSourceNode.prototype.start
          AudioBufferSourceNode.prototype.start = function(...args) {
            for (let i=0;i<2;i++) peaks[i]=Math.max(peaks[i],...this.buffer.getChannelData(i))
            play.apply(this,args)
          }
          for (const type of ['keydown','keyup']) document.addEventListener(type,e=>{
            if(e.code==='Space') window.probe={x:12,white:type==='keydown',start:performance.now()}
          },true)
        }""")
        page.goto((args.link or Path(".build/stream-lab/link")).read_text().strip())
        page.wait_for_function("times.length >= 45 || ws.readyState === WebSocket.CLOSED")
        assert page.evaluate("ws.readyState === WebSocket.OPEN"), page.locator("output").text_content()
        print(page.locator("output").text_content(), page.evaluate("times.length"))
        page.mouse.click(450, 300)
        page.wait_for_function("document.activeElement === canvas && !document.pointerLockElement")
        page.keyboard.down("Space")
        page.wait_for_function("!window.probe")
        page.keyboard.up("Space")
        page.wait_for_function("!window.probe")
        page.evaluate("samples.length=0")
        page.locator("button").click()
        page.wait_for_function("document.pointerLockElement !== null")
        page.keyboard.press("r")
        page.evaluate("window.probe={x:48,white:false}")
        page.wait_for_function("!window.probe")
        page.wait_for_timeout(150)
        page.mouse.down()
        page.mouse.up()
        page.wait_for_function("Math.min(...peaks) > .01")
        print("audio", page.evaluate("peaks"))
        page.evaluate("window.probe={x:48,white:true}")
        page.mouse.move(840, 380)
        page.wait_for_timeout(300)
        assert page.evaluate("!window.probe"), "No positive raw mouse motion"
        assert min(page.evaluate("peaks")) > 0.01, "Missing stereo hit sound"
        page.evaluate("times.length=0")
        for _ in range(12):
            for event in (page.keyboard.down, page.keyboard.up):
                event("Space")
                page.wait_for_function("!window.probe")
                page.wait_for_timeout(65)
        assert page.evaluate("samples.length") == 24
        print(
            "fps",
            page.evaluate("1000*(times.length-1)/(times.at(-1)-times[0])"),
            "ms",
            distribution(page.evaluate("samples")),
        )
        browser.close()


if __name__ == "__main__":
    main()
