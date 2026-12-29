"""Check only the running studio's configured viewer listener, without a player or creator key."""

import asyncio
import json
import re
import ssl
import time
from urllib.parse import urlsplit

import aiohttp

from .game import ROOT, milliseconds

INSTANCE = "X-PTM-Instance"
PRIVATE = (
    "/studio",
    "/wall",
    "/metrics",
    "/api/ops",
    "/api/check-viewer",
    "/api/library",
    "/api/library/test/start/preview",
    "/api/results",
    "/api/feedback",
    "/api/results/test/tests/1",
    "/api/results/test/download",
    "/api/results/test/reports/1",
    "/api/checks/test/junit",
    "/api/history",
    "/api/history/test",
    "/api/history/test/junit",
    "/api/wall",
    "/api/case/test",
    "/api/replay/test",
    "/api/rekey",
    "/api/suspend",
    "/api/stop",
)


class ViewerProblem(ValueError):
    """Safe to show in the private studio. Do not include network response text or tokens."""


def endpoint(origin, *, require_https=False):
    if not origin:
        raise ViewerProblem("Start the studio with a separate viewer port first.")
    parts = urlsplit(origin)
    if (
        parts.path
        or parts.query
        or parts.fragment
        or not parts.hostname
        or not re.fullmatch(r"[a-z0-9.-]+(?::[0-9]{1,5})?", parts.netloc)
        or parts.port == 0
    ):
        raise ViewerProblem("Unexpected viewer origin. Check the studio configuration.")
    if parts.scheme == "https":
        return True
    if parts.scheme != "http" or parts.hostname != "127.0.0.1" or not parts.port:
        raise ViewerProblem("Expected an HTTPS viewer origin or a local viewer port.")
    if require_https:
        raise ViewerProblem("No HTTPS origin configured. Set viewer_url before going live.")
    return False


async def reject_redirect(*_):
    raise ViewerProblem("The viewer listener must respond without a redirect.")


async def small_json(response):
    if response.content_type != "application/json":
        raise ViewerProblem("Expected a studio JSON response.")
    data = bytearray()
    async for chunk in response.content.iter_chunked(1024):
        data.extend(chunk)
        if len(data) > 1024:
            raise ViewerProblem("Unexpectedly large health response.")
    return json.loads(data)


def assets():
    """A successful reverse proxy can still serve old scripts or a generic fallback page."""
    root = ROOT / "web"
    return {
        path.name: path.read_bytes()
        for path in sorted(root.iterdir())
        if path.suffix in (".js", ".css") or path.name in ("index.html", "check.html")
    }


async def matches(response, expected):
    offset = 0
    async for chunk in response.content.iter_chunked(16384):
        if chunk != expected[offset : offset + len(chunk)]:
            return False
        offset += len(chunk)
    return offset == len(expected)


async def check(origin, expected, *, ca_file=None, require_https=False):
    tls = endpoint(origin, require_https=require_https)
    if not expected or not re.fullmatch("[0-9a-f]{24}", expected):
        raise ViewerProblem("Restart the studio with this release before checking the viewer.")
    if ca_file and not tls:
        raise ViewerProblem("A trusted CA file is only used with HTTPS.")
    context = await asyncio.to_thread(ssl.create_default_context, cafile=ca_file) if tls else True
    files = await asyncio.to_thread(assets)
    trace = aiohttp.TraceConfig()
    trace.on_request_redirect.append(reject_redirect)
    start = time.monotonic()
    stage = "health"
    try:
        # Always use a fresh anonymous client. No forwarded Authorization,
        # cookies, environment proxy or automatic redirects, including WSS.
        async with (
            asyncio.timeout(30),
            aiohttp.ClientSession(
                cookie_jar=aiohttp.DummyCookieJar(),
                connector=aiohttp.TCPConnector(ssl=context),
                timeout=aiohttp.ClientTimeout(total=8),
                trace_configs=[trace],
                headers={"Accept-Encoding": "identity"},
                trust_env=False,
            ) as client,
        ):
            async with client.get(origin + "/health", allow_redirects=False) as r:
                if (
                    r.status != 200
                    or r.headers.get(INSTANCE) != expected
                    or await small_json(r) != {"status": "alive"}
                ):
                    raise ViewerProblem("The viewer origin does not reach this running studio.")
            stage = "readiness"
            async with client.get(origin + "/ready", allow_redirects=False) as r:
                ready = r.status == 200
                if r.status not in (200, 503) or await small_json(r) != {"ready": ready}:
                    raise ViewerProblem("Unexpected response from viewer readiness.")
            page = files.pop("index.html")
            for route, content in (("/play", page), ("/lobby", page), ("/check", files.pop("check.html"))):
                stage = "page " + route
                async with client.get(origin + route, allow_redirects=False) as r:
                    if (
                        r.status != 200
                        or r.content_type != "text/html"
                        or "no-store" not in r.headers.get("Cache-Control", "").lower()
                        or "no-referrer" not in r.headers.get("Referrer-Policy", "").lower()
                        or "frame-ancestors 'none'" not in r.headers.get("Content-Security-Policy", "")
                        or not await matches(r, content)
                    ):
                        raise ViewerProblem(f"Check the viewer page at {route} and proxy response headers.")
            stage = "scripts and styles"
            for name, content in files.items():
                types = (
                    ("text/css",)
                    if name.endswith(".css")
                    else ("application/javascript", "text/javascript")
                )
                async with client.get(origin + "/" + name, allow_redirects=False) as r:
                    if r.status != 200 or r.content_type not in types or not await matches(r, content):
                        raise ViewerProblem(
                            f"Viewer file {name} is missing or different. Check the proxy and cache."
                        )
            stage = "viewer-only routing"
            for path in PRIVATE:
                async with client.get(origin + path, allow_redirects=False) as r:
                    if r.status != 404:
                        raise ViewerProblem(
                            f"The viewer proxy must return 404 for {path}. Check its upstream."
                        )
            stage = "WebSocket upgrade"
            async with client.ws_connect(origin + "/api/live", origin=origin, max_msg_size=1024) as ws:
                await ws.send_str("viewer-health-check")
                message = await ws.receive(timeout=6)
                if message.type != aiohttp.WSMsgType.TEXT or message.json() != {"ended": True}:
                    raise ViewerProblem("Anonymous viewer connection was not refused as expected.")
    except ViewerProblem:
        raise
    except (aiohttp.ClientConnectorCertificateError, aiohttp.ClientSSLError) as exc:
        raise ViewerProblem(
            "Viewer TLS verification failed. Check hostname and certificate trust."
        ) from exc
    except (ValueError, RecursionError) as exc:
        raise ViewerProblem(f"Unexpected response while checking viewer {stage}.") from exc
    except (TimeoutError, aiohttp.ClientError, ConnectionError) as exc:
        raise ViewerProblem(f"Could not confirm viewer {stage}. Check the listener and proxy.") from exc
    return {
        "ready": ready,
        "transport": "https" if tls else "loopback",
        "same_studio": True,
        "viewer_page": True,
        "lobby_page": True,
        "device_check_page": True,
        "matching_assets": len(files),
        "private_routes_hidden": True,
        "websocket": True,
        "elapsed_ms": milliseconds(start),
    }
