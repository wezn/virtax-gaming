"""Exercise a Gamecast source with headless Chromium."""

import argparse
import json
from itertools import pairwise
from pathlib import Path

from playwright.sync_api import sync_playwright

from tools.slipstream_test import distribution

SWATCHES = [
    [0, 0, 0],
    [255, 255, 255],
    [128, 128, 128],
    [255, 0, 0],
    [0, 255, 0],
    [0, 0, 255],
    [255, 89, 41],
    [51, 255, 217],
]


def color_stats(patches):
    """Compare the centers of eight solid test patches with the D3D11 colors."""
    errors = [
        abs(actual - expected)
        for rgb, reference in zip(patches, SWATCHES, strict=True)
        for actual, expected in zip(rgb, reference, strict=True)
    ]
    return {"canvas_rgb": patches, "max_channel_error": max(errors)}


def frame_stats(ids, elapsed):
    """Read an eight-bit shader counter across wraps, drops and duplicates."""
    deltas = [(b - a) % 256 for a, b in pairwise(ids)]
    fresh = sum(bool(delta) for delta in deltas)
    if not fresh or max(deltas) > 127:
        raise AssertionError("Missing or inconsistent game frame markers")
    return {
        "fresh_canvas_fps": round(fresh / elapsed, 2),
        "repeated_frames": len(deltas) - fresh,
        "skipped_game_frames": sum(deltas) - fresh,
    }


def check_locked_aim(page):
    """Check the browser's raw and compatibility events without moving the range target."""
    packets = page.evaluate("""() => {
      const sent = [], original = ws.send
      ws.send = data => sent.push(JSON.parse(data))
      try {
        for (const dx of [1, 2]) {
          canvas.dispatchEvent(new PointerEvent('pointerrawupdate', {
            bubbles:true, pointerType:'mouse', movementX:dx, movementY:-1
          }))
        }
        // The browser's frame-aligned event includes both earlier samples.
        canvas.dispatchEvent(new MouseEvent('mousemove', {bubbles:true, movementX:3, movementY:-2}))
        return sent
      } finally { ws.send = original }
    }""")
    assert packets == [["move", 1, -1], ["move", 2, -1]], packets


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", choices=("windows", "flight"), default="windows")
    parser.add_argument("--link", type=Path)
    parser.add_argument("--report", type=Path, help="save Windows canvas and input measurements as JSON")
    parser.add_argument("--rounds", type=int, default=12, help="Windows Space press and release pairs")
    parser.add_argument("--frame-ids", action="store_true", help="check the range draw counter and colors")
    parser.add_argument(
        "--expect-size", choices=("1600x900", "1920x1080", "2560x1440"), help="require this decoded size"
    )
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
          window.decodedSizes = new Set()
          window.peaks = [0,0]
          window.played = 0
          window.samples = []
          window.moves = []
          window.ids = []
          window.decodeDelays = []
          window.sizes = []
          const submitted = new Map()
          const decode = VideoDecoder.prototype.decode
          VideoDecoder.prototype.decode = function(chunk) {
            submitted.set(chunk.timestamp, [performance.now(), chunk.byteLength])
            return decode.call(this,chunk)
          }
          document.addEventListener('mousemove', e=>{
            if(document.pointerLockElement) moves.push(e.movementX)
          },true)
          const draw = CanvasRenderingContext2D.prototype.drawImage
          CanvasRenderingContext2D.prototype.drawImage = function(...args) {
            draw.apply(this,args)
            decodedSizes.add(args[0].displayWidth + 'x' + args[0].displayHeight)
            const now = performance.now()
            times.push(now)
            const stamp = args[0].timestamp
            const chunk = submitted.get(stamp)
            if (window.checkIds && chunk) {
              decodeDelays.push(now-chunk[0])
              sizes.push(chunk[1])
            }
            submitted.delete(stamp)
            if (window.checkIds) {
              const row = this.getImageData(64,8,128,1).data
              let id = 0
              for(let i=0;i<8;i++) id |= (row[4*(16*i+8)] > 128) << i
              ids.push(id)
            }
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
        if args.expect_size:
            decoded = page.evaluate("[...decodedSizes]")
            canvas = page.evaluate("canvas.width + 'x' + canvas.height")
            assert decoded == [args.expect_size] and canvas == args.expect_size, (decoded, canvas)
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
        page.wait_for_function("ctx.getImageData(canvas.width/2-280,74,1,1).data[1] < 140")
        page.wait_for_function("audio?.state === 'running' && played >= 10")
        page.wait_for_timeout(150)
        page.evaluate("peaks.fill(0)")
        page.mouse.down()
        page.mouse.up()
        page.wait_for_function("ctx.getImageData(canvas.width/2-280,74,1,1).data[1] > 180")
        page.wait_for_function("Math.min(...peaks) > .01")
        print("audio", page.evaluate("peaks"))
        page.evaluate("window.probe={x:48,white:true}")
        # The first event after acquiring pointer lock can carry a zero delta.
        for x in range(680, 961, 40):
            page.mouse.move(x, 380)
            page.wait_for_timeout(15)
        assert page.evaluate("moves.some(dx => dx > 0)"), "Browser emitted no positive motion"
        page.wait_for_function("!window.probe")
        check_locked_aim(page)
        page.keyboard.press("r")
        page.wait_for_function("ctx.getImageData(48,12,1,1).data[0] < 100")
        page.wait_for_function("ctx.getImageData(canvas.width/2-280,74,1,1).data[1] < 140")
        assert min(page.evaluate("peaks")) > 0.01, "Missing stereo hit sound"
        page.evaluate("enabled => { times.length=0; window.checkIds=enabled }", args.frame_ids)
        for i in range(args.rounds * 2):
            event = page.keyboard.up if i % 2 else page.keyboard.down
            event("Space")
            page.wait_for_function("!window.probe")
            # Vary the input phase so a fixed timer doesn't favor one frame rate.
            page.wait_for_timeout(47 + (i * 17) % 37)
        samples = page.evaluate("samples")
        assert len(samples) == args.rounds * 2
        frames, ids, delays, sizes = page.evaluate("[times, ids, decodeDelays, sizes]")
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
        if args.frame_ids:
            assert len(ids) == len(frames) == len(delays) == len(sizes)
            counts = frame_stats(ids, duration)
            counts["decode_to_canvas_ms"] = distribution(delays)
            counts["draw_interval_ms"] = distribution([b - a for a, b in pairwise(frames)])
            counts["video_mbps"] = round(sum(sizes[1:]) * 8e-6 / duration, 2)
            colors = page.evaluate("""() => {
              const row = ctx.getImageData(192, 8, 128, 1).data
              return Array.from({length:8}, (_, i) => {
                const start = (16*i + 8)*4
                return Array.from(row.slice(start, start+3))
              })
            }""")
            report["steady"].update(counts)
            report["test_colors"] = color_stats(colors)
            print(counts)
            print("colors", report["test_colors"])
            assert report["test_colors"]["max_channel_error"] <= 12, "Unexpected AV1 color shift"
        if args.report:
            args.report.write_text(json.dumps(report, indent=2) + "\n")
        browser.close()


if __name__ == "__main__":
    main()
