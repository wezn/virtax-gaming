"""Verify the browser presents exact frames in an isolated four-arrow playtest."""

import argparse
import json
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

from serve.game import ROOT, WEBP
from tools.prove import ensure, save
from tools.walkthrough import action, studio

# Watch the actual visible element on display refreshes. Counting WebSocket
# messages would also count updates that got superseded before a paint.
# Use the guest's top-first PPM byte order for both still and moving frames.
WATCH = r"""
(() => {
  window.monitorHash = async rgba => {
    const header = new TextEncoder().encode('P6\n1280 720\n255\n')
    const rgb = new Uint8Array(header.length + 1280*720*3)
    rgb.set(header)
    for(let i=0, j=header.length; i<rgba.length; i+=4) {
      rgb[j++] = rgba[i]; rgb[j++] = rgba[i+1]; rgb[j++] = rgba[i+2]
    }
    const sum = await crypto.subtle.digest('SHA-256',rgb)
    return Array.from(new Uint8Array(sum),v=>v.toString(16).padStart(2,'0')).join('')
  }
  window.readPixels = canvas => canvas.getContext('2d').getImageData(0,0,1280,720).data
  const start = () => window.inputAt = performance.now()
  addEventListener('keydown', start, true)
  addEventListener('click', start, true)
  const sampler = document.createElement('canvas')
  sampler.width = 160
  sampler.height = 90
  const context = sampler.getContext('2d', {willReadFrequently: true})
  let previous, last
  window.pictures = []
  function sample(time) {
    const screen = document.querySelector('canvas[data-frame="0"][data-painted]')
    if (screen && screen.dataset.painted !== previous && screen.getBoundingClientRect().width) {
      previous = screen.dataset.painted
      context.drawImage(screen,0,0,160,90)
      const bytes = context.getImageData(0,0,160,90).data
      const values = new Uint32Array(bytes.buffer)
      let fingerprint = 0
      for (let i = 0; i < values.length; ++i) fingerprint = Math.imul(fingerprint ^ values[i], 16777619)
      if (last !== undefined && fingerprint !== last) {
        pictures.push(Math.round(time - window.inputAt))
        if (window.samples) samples.push(readPixels(screen))
      }
      last = fingerprint
    }
    requestAnimationFrame(sample)
  }
  requestAnimationFrame(sample)
})()
"""

READBACK = """async (channel = 0) => {
  const canvas = document.querySelector(`[data-frame="${channel}"]`)
  if (canvas.width !== 1280 || canvas.height !== 720 ||
      getComputedStyle(canvas).imageRendering === 'pixelated') throw Error('Unexpected display scaling')
  return monitorHash(readPixels(canvas))
}"""


def exercise(browser, link, cli, studio_page, index, mobile, out, check_pan=False):
    page = browser.new_page(
        viewport={"width": 390 if mobile else 1280, "height": 844},
        is_mobile=mobile and browser.browser_type.name != "firefox",
        has_touch=mobile,
        device_scale_factor=2 if mobile else 1,
    )
    page.set_default_timeout(30000)
    errors, sizes, hashes = [], [], []
    formats, pans, gaps, promotions = [], [], [], []
    page.on("pageerror", lambda err: errors.append(err.name))

    def packet(msg):
        if isinstance(msg, bytes):
            webp = msg.startswith(b"\0RIFF") and msg[9:17] == b"WEBPVP8L"
            ensure(webp or msg[:9] == b"\0\x89PNG\r\n\x1a\n", "Unexpected viewer image")
            formats.append("webp" if webp else "png")
            sizes.append(len(msg) - 1)
        elif 0 in (data := json.loads(msg)).get("updates", []):
            hashes.append(data["room"]["game"]["sha"])
            region = data.get("regions", {}).get("0", {})
            if "pan" in region:
                pans.append(region["pan"])
                if len(hashes) > 1 and region["previous"]:
                    promotions.append(region["pan"])
                if "gap" in region:
                    gaps.append(region["gap"][0])

    page.on("websocket", lambda ws: ws.on("framereceived", packet))
    page.add_init_script(WATCH)
    page.goto(link)
    page.wait_for_selector('[data-button="3"]:enabled')
    label = "phone" if mobile else "desktop"

    def verify():
        page.wait_for_selector('canvas[data-frame="0"][data-painted]')
        actual = page.evaluate(READBACK, 0)
        record = json.loads(cli("status"))["room"]["seats"][index]["game"]
        ensure(actual == record["sha"], "The displayed picture differs from the native monitor")
        return record

    verify()
    opening_bytes = sizes[0]
    page.locator(".screen").screenshot(path=out / f"{label}.png")
    # Hold one studio decode across several moves. Let the player keep
    # playing while the creator has to skip entire batches and their bases.
    studio_page.evaluate("""() => {
      const decode = HTMLImageElement.prototype.decode
      window.resume = null
      HTMLImageElement.prototype.decode = async function() {
        HTMLImageElement.prototype.decode = decode
        await new Promise(ok => window.resume = ok)
        return decode.call(this)
      }
    }""")
    result = []
    checked = 0
    for step, button in enumerate((3, 3, 4, 3, 1)):
        page.wait_for_selector(f'[data-button="{button}"]:enabled')
        # Keep the more expensive full readbacks out of the timing sample.
        page.evaluate("check => { window.pictures = []; window.samples = check ? [] : null }", step >= 3)
        sizes.clear()
        hashes.clear()
        if mobile:
            with page.expect_response(lambda r: r.url.endswith("/api/action")) as response:
                page.locator(f'[data-button="{button}"]').tap()
            ensure(response.value.ok, "Touch input failed")
        else:
            action(page, "move", key={1: "ArrowLeft", 3: "ArrowRight", 4: "ArrowDown"}[button])
        page.wait_for_selector('[data-do="move"]:enabled')
        page.evaluate("new Promise(ok => requestAnimationFrame(() => requestAnimationFrame(ok)))")
        record = verify()
        pictures = page.evaluate("pictures")
        ensure(not errors, f"Exceptions during motion: {errors}")
        ensure(hashes and len(hashes) == len(sizes) and hashes[-1] == record["sha"], "Missing final packet")
        ensure(sum(sizes) < opening_bytes, "One move downloaded more than the whole board")
        if step < 3:
            result.append(
                {
                    "painted": len(pictures),
                    "at_ms": pictures,
                    "bytes": sum(sizes),
                    "native": record["timings"],
                }
            )
            print(label, result[-1], flush=True)
        else:
            actual = page.evaluate("() => Promise.all(samples.map(monitorHash))")
            expected = iter(hashes)
            ensure(len(actual) >= 2 and all(h in expected for h in actual), "Corrupted animation pose")
            checked += len(actual)
    ensure(sum(m["painted"] for m in result) >= 12, "Too few distinct pictures during three moves")
    studio_page.wait_for_function("() => !!window.resume")
    studio_page.evaluate("() => window.resume()")
    studio_page.wait_for_function(
        "async ([channel,sha]) => (await (" + READBACK + ")(channel)) === sha",
        arg=[index + 1, record["sha"]],
    )
    print(label, checked, "moving pictures verified, delayed studio caught up.", flush=True)
    report = {"moves": result, "verified_poses": checked, "delayed_studio_matched": True}
    if check_pan:
        ensure(any(dx for dx, _ in pans) and any(dy for _, dy in pans), "Expected both scroll axes")
        ensure(set(gaps) == {0, 1}, "Expected both horizontal and vertical strip corrections")
        ensure(promotions, "Never used a newer reference during a pan")
        report.update(
            pan_frames=len(pans),
            packed_frames=len(gaps),
            camera_references=len(promotions),
            opening_bytes=opening_bytes,
        )
    if WEBP:
        ensure("webp" in formats, "No lossless WebP crops received")
        report["webp_crops"] = formats.count("webp")
        # A browser can advertise the codec but reject a particular image.
        # Corrupt one delivery, then check that the next move uses PNGs.
        page.evaluate("""() => {
          const create = URL.createObjectURL.bind(URL)
          URL.createObjectURL = blob => {
            if (blob.type !== 'image/webp') return create(blob)
            URL.createObjectURL = create
            return create(new Blob([], { type: blob.type }))
          }
          window.lastPaint = document.querySelector('[data-frame="0"]').dataset.painted
        }""")
        with page.expect_websocket() as connection:
            action(page, "move", key="ArrowLeft")
        ensure(connection.value.url.endswith("?frames=png&pan=1"), "Did not fall back to PNG")
        page.wait_for_function("""() => !document.querySelector('main').inert &&
            document.querySelector('[data-frame="0"]')?.dataset.painted !== lastPaint""")
        page.wait_for_selector('[data-do="move"]:enabled')
        ensure(verify()["tick"] == record["tick"] + 1, "Input lost or repeated during fallback")
        formats.clear()
        pans.clear()
        action(page, "move", key="ArrowLeft")
        page.wait_for_selector('[data-do="move"]:enabled')
        ensure(set(formats) == {"png"} and not errors, "Fallback did not stay on PNG")
        if check_pan:
            ensure(pans, "The PNG connection lost scrolling support")
        ensure(verify()["tick"] == record["tick"] + 2, "PNG input lost after reconnect")
        report["png_fallback"] = True
    return report


def run(out, hardware, engine, game=ROOT / ".build/startrail", check_pan=False):
    out.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory(dir=out) as private,
        studio(
            out / "studio.log",
            not hardware,
            game=game,
            state_dir=Path(private),
            options=("--seats", "2"),
        ) as (cli, _),
        sync_playwright() as pw,
    ):
        browser = getattr(pw, engine).launch()
        creator = browser.new_page()
        creator.add_init_script(WATCH)
        creator.goto(cli("link"))
        creator.wait_for_selector('[data-do="share"]:enabled', timeout=120000)
        link = cli("share")
        data = json.loads(cli("status"))
        creator.wait_for_selector('.mini canvas[data-frame="2"][data-painted]')
        report = {
            "title": data["game"]["title"],
            "engine": data["engine"],
            "renderer": data["source"]["renderer"],
            "browser": f"{engine} {browser.version}",
        }
        ensure(data["hardware"] == hardware, "Wrong rendering engine")
        report["desktop"] = exercise(browser, link, cli, creator, 0, False, out, check_pan)
        report["mobile"] = exercise(browser, link, cli, creator, 1, True, out, check_pan)
        save(out / "motion.json", report)
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument("--game", type=Path, default=ROOT / ".build/startrail", help="Any four-arrow game")
    parser.add_argument(
        "--check-pan", action="store_true", help="Require both camera axes and packed strips"
    )
    parser.add_argument(
        "--engines", nargs="+", choices=("chromium", "firefox", "webkit"), default=["chromium"]
    )
    parser.add_argument("--out", type=Path, default=ROOT / ".build/motion")
    args = parser.parse_args()
    for name in args.engines:
        run(args.out / name, args.hardware, name, args.game.resolve(), args.check_pan)
