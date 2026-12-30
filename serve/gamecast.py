"""One authenticated, loopback-only player per real-time game source."""

import asyncio
import secrets
from pathlib import Path

from aiohttp import web

PAGE = Path(__file__).resolve().parents[1] / "examples/gamecast/index.html"


def application(port, token, source, play):
    busy = False

    async def route(request):
        nonlocal busy
        host = request.host.lower()
        if host not in {f"localhost:{port}", f"127.0.0.1:{port}"}:
            raise web.HTTPForbidden()
        if request.path == "/":
            return web.FileResponse(PAGE, headers={"Content-Security-Policy": "frame-ancestors 'none'"})
        if request.headers.get("Origin") != f"http://{host}":
            raise web.HTTPForbidden()
        ws = web.WebSocketResponse(max_msg_size=256, compress=False, heartbeat=10)
        await ws.prepare(request)
        try:
            first = await ws.receive(timeout=5)
        except TimeoutError:
            await ws.close(code=1008)
            return ws
        if first.type != web.WSMsgType.TEXT or not secrets.compare_digest(
            first.data.encode(), token.encode()
        ):
            await ws.close(code=1008)
            return ws
        if busy:
            await ws.close(code=1013, message=b"Player already connected")
            return ws
        busy = True
        try:
            async with asyncio.timeout(900 if source == "flight" else None):
                await ws.send_str(source)
                await play(ws)
        except (TimeoutError, ConnectionResetError):
            pass
        finally:
            busy = False
        return ws

    server = web.Application()
    server.router.add_get("/", route)
    server.router.add_get("/stream", route)
    return server
