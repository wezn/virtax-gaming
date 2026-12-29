import asyncio
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_http import auth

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
        assert response["lobby_page"] and response["device_check_page"]
        assert response["matching_assets"] == len(viewer.assets()) - 2
        assert [path for _, path, _ in seen].count("/check") == 1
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


@pytest.mark.parametrize(
    "route", ["/lobby", "/play", "/check", "/app.js", "/check.js", "/views.js", "/style.css", "/health"]
)
async def test_reject_stale_proxy_files_and_untrusted_error_text(studio, route):
    gate = Gateway(studio, origins=set(), viewer_only=True)
    secret = "never-reprint-this-proxy-response"

    @web.middleware
    async def stale(request, handler):
        if request.path == route:
            content = (
                "text/html"
                if "." not in route
                else "text/css"
                if route.endswith(".css")
                else "text/javascript"
            )
            if route == "/health":
                content = "application/json"
            return web.Response(
                text=secret, content_type=content, headers={viewer.INSTANCE: studio.instance}
            )
        return await handler(request)

    gate.app.middlewares.insert(0, stale)
    async with TestServer(gate.app) as server:
        origin = str(server.make_url("/")).rstrip("/")
        gate.origins.add(origin)
        with pytest.raises(viewer.ViewerProblem) as problem:
            await viewer.check(origin, studio.instance)
        assert secret not in str(problem.value)
        if route != "/health":
            assert route.lstrip("/") in str(problem.value)


async def test_private_manual_check_uses_only_configured_address_and_no_credentials(studio, room):
    seen = []
    gate = Gateway(studio, origins=set(), viewer_only=True)

    @web.middleware
    async def track(request, handler):
        seen.append((request.method, request.path_qs, dict(request.headers)))
        return await handler(request)

    gate.app.middlewares.insert(0, track)
    path = "/api/check-viewer"
    owner = auth(studio.secret)
    async with TestClient(TestServer(gate.app)) as audience:
        origin = str(audience.make_url("/")).rstrip("/")
        gate.origins.add(origin)
        private = Gateway(studio, origins=set(), viewer_url=origin)
        async with TestClient(TestServer(private.app)) as admin:
            private.origins.add(str(admin.make_url("/")).rstrip("/"))
            assert (await audience.post(path, headers=owner, json={})).status == 404
            seen.clear()
            assert (await admin.post(path, json={})).status == 401
            assert (await admin.get(path, headers=owner)).status == 405
            for token in (room.invite, studio.wall_key, "a" * 43):
                assert (await admin.post(path, headers=auth(token), json={})).status == 403
            assert (await admin.post(path, headers=owner, json={"origin": origin})).status == 400
            assert (await admin.post(path + "?origin=other", headers=owner, json={})).status == 400
            assert not seen
            response = await admin.post(path, headers=owner, json={})
            assert response.status == 200
            report = await response.json()
            assert report["transport"] == "loopback" and report["websocket"] and report["ready"]
            assert not room.players and room.count == 0 and not room.reports
            assert all(
                method == "GET" and "Authorization" not in headers and "Cookie" not in headers
                for method, _, headers in seen
            )
            for token in (studio.secret, studio.wall_key, room.invite):
                assert token not in json.dumps([report, seen])


async def test_operator_probe_is_bounded_and_released_on_error(studio, monkeypatch):
    called = asyncio.Event()
    release = asyncio.Event()
    gate = Gateway(studio, origins=set(), viewer_url="https://play.example")
    path = "/api/check-viewer"
    headers = auth(studio.secret)

    async def check(origin, expected):
        assert origin == gate.viewer_url and expected == studio.instance
        called.set()
        await release.wait()
        raise viewer.ViewerProblem("Viewer TLS verification failed.")

    monkeypatch.setattr(viewer, "check", check)
    async with TestClient(TestServer(gate.app)) as admin, asyncio.timeout(5):
        gate.origins.add(str(admin.make_url("/")).rstrip("/"))
        first = asyncio.ensure_future(admin.post(path, headers=headers, json={}))
        await called.wait()
        assert (await admin.post(path, headers=headers, json={})).status == 409
        assert (await admin.get("/api/ops", headers=headers)).status == 200
        release.set()
        assert (await first).status == 422
        for _ in range(2):
            response = await admin.post(path, headers=headers, json={})
            assert response.status == 422 and "TLS" in (await response.json())["error"]
        response = await admin.post(path, headers=headers, json={})
        assert response.status == 429 and 0 < int(response.headers["Retry-After"]) <= 30
        assert not gate.checking_viewer
