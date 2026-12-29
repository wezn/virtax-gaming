import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from serve import viewer
from serve.http import Gateway


@pytest.mark.parametrize(
    "value",
    [
        "",
        "http://play.example",
        "http://localhost:1234",
        "https://user@play.example",
        "https://play.example/start",
        "https://play.example?token=1",
        "https://play.example/#key",
        "https://play.example:0",
        "http://127.0.0.1:65536",
        "ftp://example.com",
    ],
)
def test_viewer_check_has_no_arbitrary_path_or_plaintext_remote_mode(value):
    with pytest.raises(ValueError):
        viewer.endpoint(value)


async def test_viewer_check_is_anonymous_and_cannot_affect_admission(studio, room):
    gate = Gateway(studio, origins=set(), viewer_only=True)
    seen = []

    @web.middleware
    async def record(request, handler):
        seen.append((request.method, request.path, dict(request.headers)))
        response = await handler(request)
        if request.path == "/health":
            response.set_cookie("probe", "should not be forwarded")
        return response

    gate.app.middlewares.insert(0, record)
    async with TestServer(gate.app) as server:
        origin = str(server.make_url("/")).rstrip("/")
        gate.origins.add(origin)
        with pytest.raises(ValueError, match="No HTTPS"):
            await viewer.check(origin, studio.instance, require_https=True)
        with pytest.raises(ValueError, match="does not reach"):
            await viewer.check(origin, "f" * 24)
        assert len(seen) == 1
        response = await viewer.check(origin, studio.instance)
        assert response["ready"] and response["same_studio"] and response["transport"] == "loopback"
        assert response["private_routes_hidden"] and response["websocket"]
        assert room.count == 0 and not room.players and not room.reports
        assert all(
            method == "GET" and "Authorization" not in headers and "Cookie" not in headers
            for method, _, headers in seen
        )
        assert not any(s in json.dumps(seen) for s in (room.invite, studio.wall_key, studio.secret))
        studio.source.broken = True
        assert not (await viewer.check(origin, studio.instance))["ready"]


async def test_public_proxy_pointed_at_creator_is_rejected(studio):
    studio_gate = Gateway(studio, origins=set())
    async with TestServer(studio_gate.app) as server:
        origin = str(server.make_url("/")).rstrip("/")
        studio_gate.origins.add(origin)
        with pytest.raises(ValueError, match="404 for /studio"):
            await viewer.check(origin, studio.instance)


async def test_viewer_check_detects_a_misrouted_feedback_endpoint(studio):
    gate = Gateway(studio, origins=set(), viewer_only=True)

    async def wrong_listener(_):
        return web.json_response({})

    gate.app.router.add_get("/api/results/{key}/reports/{number}", wrong_listener)
    async with TestServer(gate.app) as server:
        origin = str(server.make_url("/")).rstrip("/")
        gate.origins.add(origin)
        with pytest.raises(ValueError, match="404 for /api/results/test/reports/1"):
            await viewer.check(origin, studio.instance)


async def test_websocket_redirect_is_not_followed(studio):
    gate = Gateway(studio, origins=set(), viewer_only=True)
    visited = []

    @web.middleware
    async def redirect(request, handler):
        if request.path == "/api/live":
            raise web.HTTPFound("/unexpected")
        if request.path == "/unexpected":
            visited.append(True)
        return await handler(request)

    gate.app.middlewares.insert(0, redirect)
    async with TestServer(gate.app) as server:
        origin = str(server.make_url("/")).rstrip("/")
        gate.origins.add(origin)
        with pytest.raises(ValueError, match="redirect"):
            await viewer.check(origin, studio.instance)
    assert not visited
