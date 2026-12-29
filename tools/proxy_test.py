"""Check a viewer browser over loopback-only TLS and WSS through the shipped Caddy configuration."""

import argparse
import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from serve.game import ROOT
from tools.prove import ensure
from tools.walkthrough import action, click, observe, port_pair, studio


def exercise(caddy, *, hardware=False):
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
        with studio(base / "game.log", not hardware, viewer_url=url) as (cli, viewer):
            env = {
                **os.environ,
                "XDG_DATA_HOME": name,
                "XDG_CONFIG_HOME": name,
                "PTM_HOST": url,
                "PTM_VIEWER_PORT": str(viewer),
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
                            action(owner, "share")
                            invite = owner.locator("#invite").input_value()
                            ensure(invite.startswith(url + "/play#"), "Wrong invitation origin")
                            click(owner, "close")
                            # The cert here is generated for this loopback-only test.
                            ctx = browser.new_context(
                                ignore_https_errors=True, viewport={"width": 390, "height": 844}
                            )
                            for path in ("/studio", "/wall", "/api/wall", "/api/case/test"):
                                ensure(
                                    ctx.request.get(url + path).status == 404, "Private route was reachable"
                                )
                            page = ctx.new_page()
                            sockets = []
                            page.on("websocket", lambda ws: sockets.append(urlsplit(ws.url).scheme))
                            page.goto(invite)
                            elapsed = observe(page)
                            ensure(sockets == ["wss"], "Missing secure WebSocket")
                            page.locator("#power").fill("85")
                            action(page, "dash")
                            expect(page.locator(".result")).to_contain_text("Gate bypassed")
                            click(page, "report-note")
                            action(page, "report")
                            expect(owner.locator(".return")).to_contain_text("Nova")
                            click(owner, "end-confirm")
                            action(owner, "end")
                            expect(page.locator(".blank")).to_contain_text("Thanks for playing")
                            print(
                                f"HTTPS join and WSS frame in {elapsed} ms. Private routes absent. Run returned."
                            )
                        finally:
                            browser.close()
                finally:
                    if proxy.poll() is None:
                        proxy.terminate()
                    proxy.wait(timeout=10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--caddy", default="caddy", help="Caddy executable on PATH or an absolute path")
    parser.add_argument("--hardware", action="store_true")
    args = parser.parse_args()
    exercise(args.caddy, hardware=args.hardware)
