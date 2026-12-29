"""Check a viewer browser over loopback-only TLS and WSS through the shipped Caddy configuration."""

import argparse
import io
import json
import os
import socket
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import zxingcpp
from PIL import Image
from playwright.sync_api import expect, sync_playwright

from serve.game import ROOT
from tools.prove import ensure, save
from tools.viewer_link import DELAY_MS, MBPS, viewer_link
from tools.walkthrough import action, click, measure_input, observe, port_pair, studio


def pixels(page):
    return page.locator('img[data-frame="0"]').evaluate("""async image => {
        await image.decode()
        const surface = document.createElement("canvas")
        surface.width = image.naturalWidth
        surface.height = image.naturalHeight
        surface.getContext("2d").drawImage(image, 0, 0)
        return surface.toDataURL()
    }""")


def reconnect(page, interrupt, sockets, report):
    before = pixels(page)
    page.fill("#message", "The gate let me through at 85%.")
    page.evaluate("""() => {
        window.beforeDrop = document.querySelector('img[data-frame="0"]').src
        window.dropAt = performance.now()
    }""")
    ensure(interrupt() > 0, "No test connections to interrupt")
    page.wait_for_function(
        """() => {
        const img = document.querySelector('img[data-frame="0"]')
        return !document.querySelector('main').inert && img && img.src !== beforeDrop &&
            img.complete && img.naturalWidth === 640
    }""",
        timeout=15000,
    )
    report["reconnect_ms"] = page.evaluate("Math.round(performance.now() - dropAt)")
    ensure(sockets == ["wss", "wss"], "Viewer did not reconnect over WSS")
    ensure(before == pixels(page), "Different image after reconnect")
    expect(page.locator("#message")).to_have_value("The gate let me through at 85%.")
    expect(page.locator(".identity")).to_have_text("Nova")
    report.update(same_pixels=True, draft_preserved=True)


def transcode(raw, invite):
    """Check a single encoded frame and its smaller H.264 renditions without writing the link."""

    def ffmpeg(data, *args):
        return subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-nostdin",
                "-threads",
                "2",
                "-i",
                "pipe:0",
                "-frames:v",
                "1",
                "-threads",
                "2",
                *args,
                "pipe:1",
            ],
            input=data,
            capture_output=True,
            check=True,
            timeout=20,
        ).stdout

    encoder = ("-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "28", "-preset", "fast", "-f", "h264")
    full = ffmpeg(raw, *encoder)
    checked = []
    for width, height in ((1920, 1080), (1280, 720), (854, 480)):
        video = full if width == 1920 else ffmpeg(full, "-vf", f"scale={width}:{height}", *encoder)
        png = ffmpeg(video, "-c:v", "png", "-f", "image2pipe")
        with Image.open(io.BytesIO(png)) as frame:
            ensure(frame.size == (width, height), "Unexpected encoded size")
            code = zxingcpp.read_barcode(frame, formats=zxingcpp.BarcodeFormat.QRCode)
        ensure(code and code.text == invite, f"Unreadable H.264 invitation at {height}p")
        checked.append(height)
    return checked


def decode(wall, invite, report, field):
    """Decode actual broadcast frames in memory. Never persist a working QR."""
    wall.wait_for_selector(".cardCode")
    wall.evaluate("document.fonts.ready")
    wall.evaluate("Promise.all([...document.querySelectorAll('.joinCard img')].map(i=>i.decode()))")
    report[field] = []
    for width in (1920, 1280, 854):
        wall.set_viewport_size({"width": width, "height": round(width * 9 / 16)})
        screenshot = wall.screenshot()
        with Image.open(io.BytesIO(screenshot)) as frame:
            code = zxingcpp.read_barcode(frame, formats=zxingcpp.BarcodeFormat.QRCode)
        ensure(code and code.text == invite, f"Incorrect invitation at {width}px")
        if width == 1920 and "h264" in report:
            report["h264"][field.replace("widths", "heights")] = transcode(screenshot, invite)
        report[field].append(width)
    return code.text


def show_lobby(browser, cli, owner, url, report):
    wall = browser.new_page()
    wall.goto(cli("wall"))
    expect(wall.locator(".solo")).to_be_visible()
    # Exercise the system share affordance without invoking an OS picker
    # or transmitting a real invitation. Cancellation must leave it usable.
    owner.evaluate("""() => {
      window.offered = []
      Object.defineProperty(navigator, 'share', {value: async data => {
        if (data.url === document.querySelector('#invite').value &&
            Object.keys(data).sort().join(',') === 'title,url')
          window.offered.push(new URL(data.url).pathname)
        throw new DOMException('Cancelled', 'AbortError')
      }})
      Object.defineProperty(navigator, 'clipboard', {value: {
        async writeText(text) { window.copiedLobby = text }
      }})
    }""")
    expect(owner.locator('.pageTitle [data-do="share"]')).to_have_text("Share with chat")
    click(owner, "wall")
    expect(owner.locator('[data-do="share-link"]')).to_have_count(0)
    owner.keyboard.press("Escape")
    click(owner, "setup")
    expect(owner.locator(".setupSteps")).to_contain_text(urlsplit(url).netloc)
    expect(owner.locator("#streamStatus")).to_contain_text("1 stream view connected")
    action(owner, "lobby-open")
    link = cli("lobby")
    ensure(link.startswith(url + "/lobby#"), "Wrong lobby origin")
    click(owner, "share-link")
    expect(owner.locator("dialog")).to_be_visible()
    action(owner, "lobby-show-card")
    expect(owner.locator(".cardLive")).to_contain_text("Lobby QR on stream")
    opened = decode(wall, link, report, "waiting_qr_widths")
    phone = browser.new_page(ignore_https_errors=True, viewport={"width": 390, "height": 844})
    phone.goto(opened)
    expect(phone.locator(".lobbyWait")).to_be_visible(timeout=15000)
    action(owner, "lobby-hide-card")
    expect(wall.locator(".solo")).to_be_visible()
    cli("lobby-qr", "on")
    expect(wall.locator(".cardCode")).to_be_visible()
    action(owner, "share")
    expect(wall.locator(".tile")).to_have_count(4)
    expect(wall.locator(".cardCode")).to_have_count(0)
    click(owner, "share-link")
    ensure(owner.evaluate("window.offered") == ["/lobby", "/play"], "Unexpected share data")
    owner.keyboard.press("Escape")
    cli("list-room")
    click(owner, "copy-pinned")
    ensure(owner.evaluate("window.copiedLobby") == link, "A listed round copied the wrong URL")
    click(owner, "link")
    report["pinned_link_copied"] = True
    report["share_sheet_simulated"] = True
    expect(phone.locator("#enterRound")).to_be_enabled(timeout=15000)
    cli("lobby-qr", "on")
    decode(wall, link, report, "listed_qr_widths")
    cli("lobby-qr", "off")
    expect(wall.locator(".tile")).to_have_count(4)
    cli("lobby-qr", "on")
    expect(wall.locator(".cardCode")).to_be_visible()
    cli("hide-room")
    expect(wall.locator(".tile")).to_have_count(4)
    expect(phone.locator(".lobbyWait")).to_be_visible(timeout=15000)
    cli("close-lobby")
    expect(phone.locator(".blank")).to_contain_text("Lobby closed", timeout=15000)
    ensure(json.loads(cli("status"))["room"]["joined"] == 0, "Lobby scan reserved a seat")
    report["lobby_scan_reserved_seats"] = 0
    phone.close()
    return wall


def scan_card(wall, cli, owner, invite, report):
    expect(wall.locator(".tile")).to_have_count(4)
    expect(wall.locator(".cardCode")).to_have_count(0)
    check = json.loads(cli("check-viewer", "--require-https", "--require-stream-view"))
    ensure(check["stream_views"] == 1 and check["ready"], "Live stream view was not counted")
    report["stream_views_at_check"] = check["stream_views"]
    action(owner, "show-card")
    opened = decode(wall, invite, report, "qr_widths")
    action(owner, "hide-card")
    expect(wall.locator(".tile")).to_have_count(4)
    expect(wall.locator(".cardCode")).to_have_count(0)
    wall.close()
    return opened


def check_device(ctx, url, cli):
    """The viewer may already have a play ticket. A check must leave it alone."""
    phone = ctx.new_page()
    frames, sockets, requests = [], [], []

    def opened(ws):
        sockets.append(ws.url)
        ws.on("framesent", frames.append)

    phone.add_init_script("""
        sessionStorage.setItem('ptm.seat', 'untouched')
        sessionStorage.setItem('ptm.draft', 'still typing')
    """)
    phone.on("websocket", opened)
    phone.on("request", requests.append)
    phone.goto(url + "/check#unused")
    button = phone.locator("#testConnection")
    expect(button).to_be_enabled()
    ensure(phone.url == url + "/check" and not sockets, "Device used a link or opened a socket early")
    button.click()
    expect(phone.locator("#checkResult")).to_contain_text("Connection passed", timeout=20000)
    ensure(sockets == [url.replace("https://", "wss://") + "/api/live"], "Wrong test socket")
    ensure(frames == ["viewer-health-check"], "Device sent more than a fixed anonymous probe")
    ensure(
        all(
            req.method == "GET"
            and "authorization" not in req.headers
            and urlsplit(req.url).path not in ("/api/join", "/api/lobby", "/api/state")
            for req in requests
        ),
        "Device checked a private route or sent credentials",
    )
    ensure(
        phone.evaluate(
            "sessionStorage.getItem('ptm.seat') === 'untouched' && "
            "sessionStorage.getItem('ptm.draft') === 'still typing'"
        ),
        "Device check modified play data",
    )
    phone.close()
    ensure(json.loads(cli("status"))["room"]["joined"] == 0, "Device check reserved a game")
    return {"wss": True, "anonymous": True, "preserved_tab": True, "reserved_seats": 0}


def check_devices(driver, ctx, url, cli, all_browsers):
    results = {"chromium": check_device(ctx, url, cli)}
    if all_browsers:
        for engine in ("firefox", "webkit"):
            browser = getattr(driver, engine).launch()
            try:
                extra = browser.new_context(
                    ignore_https_errors=True, viewport={"width": 390, "height": 844}
                )
                results[engine] = check_device(extra, url, cli)
            finally:
                browser.close()
    return results


def exercise(caddy, *, hardware=False, constrained=False, encoded_qr=False, all_browsers=False):
    if os.sep in caddy:
        caddy = str(Path(caddy).resolve(strict=True))
    report = {
        "timestamp": datetime.now(UTC).isoformat(),
        "one_way_delay_ms": DELAY_MS if constrained else 0,
        "mbps_per_direction_per_connection": MBPS if constrained else None,
    }
    if encoded_qr:
        report["h264"] = {"encoder": "libx264", "crf": 28, "pixel_format": "yuv420p"}
    port, _ = port_pair()
    url = f"https://localhost:{port}"
    with tempfile.TemporaryDirectory(prefix="ptm-proxy-") as name:
        base = Path(name)
        cert, key = base / "server.crt", base / "server.key"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-keyout",
                key,
                "-out",
                cert,
                "-subj",
                "/CN=localhost",
                "-addext",
                "subjectAltName=DNS:localhost",
            ],
            check=True,
            capture_output=True,
        )
        production = (ROOT / "deploy/Caddyfile").read_text()
        config = base / "Caddyfile"
        # Keep the production reverse_proxy stanza unchanged. Limit the temporary
        # endpoint to loopback and use a local test cert without ACME or trust changes.
        config.write_text(
            "{\nadmin off\nauto_https disable_redirects\n}\n"
            + production.replace(
                "{$PTM_HOST} {", "{$PTM_HOST} {\n bind 127.0.0.1\n tls " + str(cert) + " " + str(key)
            )
        )
        with (
            studio(
                base / "game.log", not hardware, viewer_url=url, options=("--max-per-ip", "1"), ca_file=cert
            ) as (
                cli,
                viewer,
            ),
            viewer_link(viewer, constrained=constrained) as (target, interrupt),
        ):
            env = {
                **os.environ,
                "XDG_DATA_HOME": name,
                "XDG_CONFIG_HOME": name,
                "PTM_HOST": url,
                "PTM_VIEWER_PORT": str(target),
            }
            with subprocess.Popen(
                [caddy, "run", "--config", config],
                env=env,
                cwd=base,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            ) as proxy:
                try:
                    deadline = time.monotonic() + 8
                    while time.monotonic() < deadline:
                        if proxy.poll() is not None:
                            raise RuntimeError(proxy.stderr.read().decode())
                        try:
                            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                                break
                        except OSError:
                            time.sleep(0.08)
                    with sync_playwright() as driver:
                        browser = driver.chromium.launch()
                        try:
                            owner = browser.new_page()
                            owner.set_default_timeout(90000)
                            owner.goto(cli("link"))
                            owner.wait_for_selector("#power:enabled")
                            check = json.loads(
                                cli("check-viewer", "--ca-file", str(cert), "--require-https")
                            )
                            ensure(
                                check["ready"] and check["transport"] == "https" and check["websocket"],
                                "Viewer check failed",
                            )
                            report["viewer_check"] = check
                            wall = show_lobby(browser, cli, owner, url, report)
                            invite = owner.locator("#invite").input_value()
                            ensure(invite.startswith(url + "/play#"), "Wrong invitation origin")
                            click(owner, "check-viewer")
                            expect(owner.locator(".viewerCheck [role=status]")).to_contain_text(
                                "passed from this host", timeout=38000
                            )
                            ensure(json.loads(cli("status"))["room"]["joined"] == 0, "Probe took a seat")
                            report["studio_viewer_check"] = True
                            invite = scan_card(wall, cli, owner, invite, report)
                            # The cert here is generated for this loopback-only test.
                            ctx = browser.new_context(
                                ignore_https_errors=True, viewport={"width": 390, "height": 844}
                            )
                            report["device_checks"] = check_devices(driver, ctx, url, cli, all_browsers)
                            for path in (
                                "/studio",
                                "/wall",
                                "/metrics",
                                "/api/ops",
                                "/api/library",
                                "/api/library/test/start/preview",
                                "/api/history",
                                "/api/history/test",
                                "/api/history/test/junit",
                                "/api/results",
                                "/api/feedback",
                                "/api/results/test/tests/1",
                                "/api/results/test/download",
                                "/api/results/test/reports/1",
                                "/api/checks/test/junit",
                                "/api/wall",
                                "/api/case/test",
                                "/api/replay/test",
                            ):
                                ensure(
                                    ctx.request.get(url + path).status == 404, "Private route was reachable"
                                )
                            for path in ("/api/rekey", "/api/stop", "/api/suspend", "/api/check-viewer"):
                                ensure(
                                    ctx.request.post(url + path, data={}).status == 404,
                                    "Private control was reachable",
                                )
                            page = ctx.new_page()
                            sockets = []
                            page.on("websocket", lambda ws: sockets.append(urlsplit(ws.url).scheme))
                            page.goto(invite)
                            elapsed = observe(page)
                            report.update(browser=browser.version, join_ms=elapsed)
                            ensure(sockets == ["wss"], "Missing secure WebSocket")
                            limited = ctx.request.post(
                                url + "/api/join",
                                data={},
                                headers={
                                    "X-PTM-Client-IP": "192.0.2.2",
                                    "Authorization": "Bearer " + urlsplit(invite).fragment,
                                },
                            )
                            ensure(limited.status == 429, "Proxy address limit did not apply")
                            report["address_limit"] = limited.status
                            page.locator("#power").fill("85")
                            measure_input(page)
                            action(page, "dash")
                            expect(page.locator(".result")).to_contain_text("Gate bypassed", timeout=15000)
                            page.wait_for_selector("[data-measured=yes]")
                            report["click_to_frame_ms"] = page.evaluate("window.latency")
                            click(page, "report-note")
                            if interrupt:
                                reconnect(page, interrupt, sockets, report)
                            action(page, "report")
                            expect(owner.locator(".return")).to_contain_text("Nova", timeout=20000)
                            expect(page.locator(".submitted")).to_contain_text("Run sent", timeout=15000)
                            state = json.loads(cli("status"))
                            room = state["room"]
                            ensure(state["hardware"] == hardware, "Unexpected renderer")
                            ensure(
                                room["joined"] == room["runs"] == len(room["reports"]) == 1, "Duplicate run"
                            )
                            frame = room["seats"][0]["game"]["sha"]
                            ensure(room["reports"][0]["handoff"]["sha"] == frame, "Wrong game returned")
                            report.update(
                                engine=state["engine"],
                                renderer=state["source"]["renderer"],
                                sockets=sockets,
                                joined=room["joined"],
                                runs=room["runs"],
                                private_routes_absent=True,
                                handoff=frame,
                            )
                            click(owner, "end-confirm")
                            action(owner, "end")
                            expect(page.locator(".blank")).to_contain_text("Thanks for playing")
                            print(
                                f"HTTPS join and WSS frame in {elapsed} ms. Private routes absent. Run returned."
                            )
                            return report
                        finally:
                            browser.close()
                finally:
                    if proxy.poll() is None:
                        proxy.terminate()
                    proxy.wait(timeout=10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--caddy", default="caddy", help="Caddy executable name or path")
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument(
        "--all-browsers",
        action="store_true",
        help="Also check the viewer's HTTPS and WSS diagnostic in Firefox and WebKit",
    )
    parser.add_argument(
        "--encoded-qr", action="store_true", help="Decode 1080p, 720p and 480p H.264 cards using FFmpeg"
    )
    parser.add_argument(
        "--constrained", action="store_true", help="Add delay, limit throughput and test WSS recovery"
    )
    parser.add_argument("--out", type=Path, help="Optional path for measured results")
    args = parser.parse_args()
    result = exercise(
        args.caddy,
        hardware=args.hardware,
        constrained=args.constrained,
        encoded_qr=args.encoded_qr,
        all_browsers=args.all_browsers,
    )
    if args.out:
        args.out.parent.mkdir(exist_ok=True, parents=True)
        save(args.out, result)
    print(json.dumps(result, indent=2))
