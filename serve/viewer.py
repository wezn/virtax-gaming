"""Check only the running studio's configured viewer listener, without a player or creator key."""

import asyncio
import json
import re
import ssl
import time
from urllib.parse import urlsplit

import aiohttp

from .game import milliseconds

INSTANCE = "X-PTM-Instance"
PRIVATE = (
    "/studio",
    "/wall",
    "/metrics",
    "/api/ops",
    "/api/library",
    "/api/library/test/start/preview",
    "/api/results",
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


def endpoint(origin, *, require_https=False):
    if not origin:
        raise ValueError("Start the studio with a separate viewer port first.")
    parts = urlsplit(origin)
    if (
        parts.path
        or parts.query
        or parts.fragment
        or not parts.hostname
        or not re.fullmatch(r"[a-z0-9.-]+(?::[0-9]{1,5})?", parts.netloc)
        or parts.port == 0
    ):
        raise ValueError("Unexpected viewer origin. Check the studio configuration.")
    if parts.scheme == "https":
        return True
    if parts.scheme != "http" or parts.hostname != "127.0.0.1" or not parts.port:
        raise ValueError("Expected an HTTPS viewer origin or a local viewer port.")
    if require_https:
        raise ValueError("No HTTPS origin configured. Set viewer_url before going live.")
    return False


async def reject_redirect(*_):
    raise ValueError("The viewer listener must respond without a redirect.")


async def small_json(response):
    if response.content_type != "application/json":
        raise ValueError("Expected a studio JSON response.")
    data = bytearray()
    async for chunk in response.content.iter_chunked(1024):
        data.extend(chunk)
        if len(data) > 1024:
            raise ValueError("Unexpectedly large health response.")
    return json.loads(data)


async def check(origin, expected, *, ca_file=None, require_https=False):
    tls = endpoint(origin, require_https=require_https)
    if not expected or not re.fullmatch("[0-9a-f]{24}", expected):
        raise ValueError("Restart the studio with this release before checking the viewer.")
    if ca_file and not tls:
        raise ValueError("A trusted CA file is only used with HTTPS.")
    context = ssl.create_default_context(cafile=ca_file) if tls else True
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
                trust_env=False,
            ) as client,
        ):
            async with client.get(origin + "/health", allow_redirects=False) as r:
                if (
                    r.status != 200
                    or r.headers.get(INSTANCE) != expected
                    or await small_json(r) != {"status": "alive"}
                ):
                    raise ValueError("The viewer origin does not reach this running studio.")
            stage = "readiness"
            async with client.get(origin + "/ready", allow_redirects=False) as r:
                ready = r.status == 200
                if r.status not in (200, 503) or await small_json(r) != {"ready": ready}:
                    raise ValueError("Unexpected response from viewer readiness.")
            stage = "viewer page"
            async with client.get(origin + "/play", allow_redirects=False) as r:
                if (
                    r.status != 200
                    or r.content_type != "text/html"
                    or "no-store" not in r.headers.get("Cache-Control", "").lower()
                    or "no-referrer" not in r.headers.get("Referrer-Policy", "").lower()
                    or "frame-ancestors 'none'" not in r.headers.get("Content-Security-Policy", "")
                ):
                    raise ValueError("Check the viewer page and proxy response headers.")
            stage = "viewer-only routing"
            for path in PRIVATE:
                async with client.get(origin + path, allow_redirects=False) as r:
                    if r.status != 404:
                        raise ValueError(
                            f"The viewer proxy must return 404 for {path}. Check its upstream."
                        )
            stage = "WebSocket upgrade"
            async with client.ws_connect(origin + "/api/live", origin=origin, max_msg_size=1024) as ws:
                await ws.send_str("viewer-health-check")
                message = await ws.receive(timeout=6)
                if message.type != aiohttp.WSMsgType.TEXT or message.json() != {"ended": True}:
                    raise ValueError("Anonymous viewer connection was not refused as expected.")
    except (aiohttp.ClientConnectorCertificateError, aiohttp.ClientSSLError) as exc:
        raise ValueError("Viewer TLS verification failed. Check hostname and certificate trust.") from exc
    except (TimeoutError, aiohttp.ClientError, ConnectionError) as exc:
        raise RuntimeError(f"Could not confirm viewer {stage}. Check the listener and proxy.") from exc
    return {
        "ready": ready,
        "transport": "https" if tls else "loopback",
        "same_studio": True,
        "viewer_page": True,
        "private_routes_hidden": True,
        "websocket": True,
        "elapsed_ms": milliseconds(start),
    }
