"""Exercise a Gamecast source with headless Chromium."""

import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

from tools.slipstream_test import distribution


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", choices=("windows", "flight"), default="windows")
    parser.add_argument("--link", type=Path)
    parser.add_argument("--report", type=Path, help="save Windows canvas and input measurements as JSON")
    parser.add_argument("--rounds", type=int, default=12, help="Windows Space press and release pairs")
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("choose at least one key pair")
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
          window.played = 0
          window.samples = []
          window.moves = []
          document.addEventListener('mousemove', e=>{
            if(document.pointerLockElement) moves.push(e.movementX)
          },true)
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
            window.played++
            for (let i=0;i<2;i++) peaks[i]=Math.max(peaks[i],...this.buffer.getChannelData(i))
            play.apply(this,args)
          }
          for (const type of ['keydown','keyup']) document.addEventListener(type,e=>{
            if(e.code==='Space') window.probe={x:12,white:type==='keydown',start:performance.now()}
          },true)
        }""")
        page.goto((args.link or Path(".build/stream-lab/link")).read_text().strip())
        page.wait_for_function("times.length >= 45 || ws.readyState === WebSocket.CLOSED", timeout=12000)
        assert page.evaluate("ws.readyState === WebSocket.OPEN"), page.locator("output").text_content()
        first_draw = round(page.evaluate("times[0]"), 2)
        print("first canvas draw ms", first_draw, flush=True)
        page.mouse.click(450, 300)
        page.wait_for_function("document.activeElement === canvas && !document.pointerLockElement")
        page.keyboard.down("Space")
        page.wait_for_function("!window.probe")
        page.keyboard.up("Space")
        page.wait_for_function("!window.probe")
        first_keys = [round(t, 2) for t in page.evaluate("samples")]
        assert len(first_keys) == 2
        print("first Space down/up ms", first_keys, flush=True)
        page.evaluate("samples.length=0")
        page.locator("button").click()
        page.wait_for_function("document.pointerLockElement !== null")
        page.keyboard.press("r")
        page.evaluate("window.probe={x:48,white:false}")
        page.wait_for_function("!window.probe")
        # Confirm the first score segment is empty after reset. The next
        # successful shot must light it up and reach both audio channels.
        page.wait_for_function("ctx.getImageData(680,74,1,1).data[1] < 140")
        page.wait_for_function("audio?.state === 'running' && played >= 10")
        page.wait_for_timeout(150)
        page.evaluate("peaks.fill(0)")
        page.mouse.down()
        page.mouse.up()
        page.wait_for_function("ctx.getImageData(680,74,1,1).data[1] > 180")
        page.wait_for_function("Math.min(...peaks) > .01")
        print("audio", page.evaluate("peaks"))
        page.evaluate("window.probe={x:48,white:true}")
        # The first event after acquiring pointer lock can carry a zero delta.
        for x in range(680, 961, 40):
            page.mouse.move(x, 380)
            page.wait_for_timeout(15)
        assert page.evaluate("moves.some(dx => dx > 0)"), "Browser emitted no positive motion"
        page.wait_for_function("!window.probe")
        page.keyboard.press("r")
        page.wait_for_function("ctx.getImageData(48,12,1,1).data[0] < 100")
        page.wait_for_function("ctx.getImageData(680,74,1,1).data[1] < 140")
        assert min(page.evaluate("peaks")) > 0.01, "Missing stereo hit sound"
        page.evaluate("times.length=0")
        for _ in range(args.rounds):
            for event in (page.keyboard.down, page.keyboard.up):
                event("Space")
                page.wait_for_function("!window.probe")
                page.wait_for_timeout(65)
        samples = page.evaluate("samples")
        assert len(samples) == args.rounds * 2
        frames = page.evaluate("times")
        duration = (frames[-1] - frames[0]) / 1000
        report = {
            "chromium": browser.version,
            "canvas": page.evaluate("[canvas.width,canvas.height]"),
            "first_canvas_draw_ms": first_draw,
            "first_space_down_up_ms": first_keys,
            "stereo_hit_peaks": page.evaluate("peaks"),
            "raw_mouse_and_score_reset": True,
            "steady": {
                "frames": len(frames),
                "seconds": round(duration, 3),
                "canvas_fps": round((len(frames) - 1) / duration, 2),
                "key_to_canvas_ms": distribution(samples),
                "transitions_ms": [round(t, 2) for t in samples],
            },
        }
        print("fps", report["steady"]["canvas_fps"], "ms", report["steady"]["key_to_canvas_ms"])
        if args.report:
            args.report.write_text(json.dumps(report, indent=2) + "\n")
        browser.close()


if __name__ == "__main__":
    main()
