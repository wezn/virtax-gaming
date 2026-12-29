"""Contract tests for our two listeners, run entirely on ephemeral loopback ports."""

import asyncio
import json
from contextlib import asynccontextmanager

import pytest
from aiohttp import WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer

from serve.http import Gateway
from serve.room import new_key


@asynccontextmanager
async def client(studio, *, private=False):
    gate = Gateway(studio, origins=set(), viewer_only=not private)
    async with TestClient(TestServer(gate.app)) as web:
        gate.origins.add(str(web.make_url("/")).rstrip("/"))
        yield web


def auth(token):
    return {"Authorization": "Bearer " + token}


async def join(web, invite, **data):
    resp = await web.post("/api/join", json=data, headers=auth(invite))
    assert resp.status == 200
    return await resp.json()


async def initial(ws, token):
    await ws.send_str(token)
    async with asyncio.timeout(3):
        state = await ws.receive_json()
        frames = {}
        expected = 2 if state.get("review") else 4 if state["role"] in ("creator", "wall") else 1
        for _ in range(expected):
            img = await ws.receive_bytes()
            assert img[1:3] == b"\xff\xd8"
            frames[img[0]] = img[1:]
        return state, frames


async def test_separate_listener_access(studio, room):
    async with client(studio) as web, client(studio, private=True) as private:
        for path in ("/studio", "/wall", "/api/case/unknown", "/api/wall"):
            assert (await web.get(path)).status == 404
        assert (await web.post("/api/stop")).status == 404
        for path in ("/play", "/icon.svg", "/app.js", "/style.css", "/views.js", "/health"):
            resp = await web.get(path)
            assert resp.status == 200
            assert resp.headers["Cache-Control"] == "no-store"
            assert resp.headers["Referrer-Policy"] == "no-referrer"
            assert "frame-ancestors 'none'" in resp.headers["Content-Security-Policy"]
            assert studio.secret not in await resp.text()
        assert (await web.get("/api/state")).status == 401
        assert (await web.get("/api/state", headers=auth(studio.secret))).status == 403
        assert (
            await web.post("/api/action", headers=auth(studio.secret), json={"op": "end"})
        ).status == 403
        assert (await web.post("/api/join", headers=auth(new_key()), json={})).status == 410
        assert (await web.post("/api/join", headers=auth(room.invite), data="{}")).status == 415
        assert (
            await web.post("/api/join", headers=auth(room.invite), json={"extra": "x" * 5000})
        ).status == 413
        a = await join(web, room.invite)
        b = await join(web, room.invite)
        assert await join(web, room.invite, resume=a["ticket"]) == a
        assert a != b
        token = a["ticket"]
        assert (await private.get("/api/case/any", headers=auth(token))).status == 403
        assert (await private.post("/api/stop", headers=auth(token))).status == 403
        assert (await private.get("/api/state", headers=auth(studio.wall_key))).status == 401
        assert (await web.get("/api/state", headers=auth(room.invite))).status == 401
        state = await (await web.get("/api/state", headers=auth(token))).json()
        assert state["role"] == "player"
        assert "source" not in state and "seats" not in state["room"]
        assert "reports" not in state["room"]
        for value in (b["ticket"], studio.secret, studio.wall_key, room.invite, room.point.name):
            assert value not in json.dumps(state)
        for op in ("share", "release", "jump", "test", "end", "stop", "pulse"):
            resp = await web.post("/api/action", headers=auth(token), json={"op": op})
            assert resp.status == 400
        assert (await web.post("/api/action", headers=auth(token), json={})).status == 400
        own = await (await private.get("/api/state", headers=auth(studio.secret))).json()
        assert own["role"] == "creator" and own["wall_key"] == studio.wall_key
        assert token not in json.dumps(own)


async def test_socket_routing_revocation_and_readonly_wall(studio, room):
    async with client(studio) as web, client(studio, private=True) as private:
        a = await join(web, room.invite)
        b = await join(web, room.invite)
        for endpoint, token, site in [
            ("/api/live", studio.secret, web),
            ("/api/live", room.invite, web),
            ("/api/live", studio.wall_key, private),
            ("/api/wall", a["ticket"], private),
        ]:
            async with site.ws_connect(endpoint) as ws:
                await ws.send_str(token)
                assert await ws.receive_json() == {"ended": True}
        await studio.command(a["ticket"], {"op": "dash", "power": 85})
        await studio.command(a["ticket"], {"op": "report", "note": "Note for creator eyes only."})
        rid = room.seats[0].player.reported
        resp = await private.get("/api/case/" + rid, headers=auth(studio.secret))
        assert resp.status == 200 and "attachment" in resp.headers["Content-Disposition"]
        case = await resp.json()
        assert case["action"] == {"dash": 85}
        assert "creator eyes" not in json.dumps(case)
        async with private.ws_connect("/api/wall") as wall, web.ws_connect("/api/live") as viewer:
            view, frames = await initial(wall, studio.wall_key)
            assert view["role"] == "wall" and set(frames) == {0, 1, 2, 3}
            for k in (
                studio.secret,
                studio.wall_key,
                room.invite,
                room.point.name,
                rid,
                "creator eyes",
                a["ticket"],
            ):
                assert k not in json.dumps(view)
            assert frames[1] != frames[2] == frames[0]
            state, own = await initial(viewer, b["ticket"])
            assert state["room"]["game"]["outcome"] == "ready"
            assert own == {0: frames[2]}
            assert room.seats[1].player.sockets == 1
            await studio.command(studio.secret, {"op": "release", "seat": 2})
            async with asyncio.timeout(3):
                assert await viewer.receive_json() == {"ended": True}
        assert (await web.get("/api/state", headers=auth(b["ticket"]))).status == 401


async def test_expected_origins_and_reconnect_burst(studio, room):
    async with client(studio) as web:
        for header in [{"Host": "elsewhere.invalid"}, {"Origin": "https://elsewhere.invalid"}]:
            assert (await web.get("/health", headers=header)).status == 403
        with pytest.raises(WSServerHandshakeError) as err:
            await web.ws_connect("/api/live", origin="https://elsewhere.invalid")
        assert err.value.status == 403
        a = await join(web, room.invite)
        for _ in range(12):
            assert (await join(web, room.invite, resume=a["ticket"])) == a
        resp = await web.post("/api/join", headers=auth(room.invite), json={"resume": a["ticket"]})
        assert resp.status == 429 and int(resp.headers["Retry-After"]) in range(1, 11)
        b = await join(web, room.invite)
        for _ in range(48):
            await web.post("/api/join", headers=auth(room.invite), json={})
        resp = await web.post("/api/join", headers=auth(room.invite), json={})
        assert resp.status == 429 and "Too many requests" in await resp.text()
        assert await join(web, room.invite, resume=b["ticket"]) == b
        assert len(room.players) == 15


async def test_return_is_opt_in_and_broadcast_only_gets_selected_screens(studio, room):
    p, bystander = (room.admit(room.invite, None) for _ in range(2))
    note = "This private report must never appear on stream."
    await studio.command(p.ticket, {"op": "dash", "power": 85})
    await studio.command(p.ticket, {"op": "report", "note": note})
    report = room.reports[p.reported]
    present = {"op": "present", "id": report.id, "view": "run"}
    hidden = (
        studio.secret,
        studio.wall_key,
        p.ticket,
        bystander.ticket,
        room.invite,
        note,
        report.id,
        report.point.name,
        room.point.name,
        studio.source.name,
    )
    async with client(studio, private=True) as private, client(studio) as public:

        async def on_air(mode, expected):
            async with private.ws_connect("/api/wall") as wall:
                state, frames = await initial(wall, studio.wall_key)
                assert "source" not in state and state["room"] is None
                assert state["review"]["mode"] == mode
                assert not any(item in json.dumps(state) for item in hidden)
                assert frames == {k: v.jpeg for k, v in expected.items()}

        async def change(token, status):
            response = await private.post("/api/action", headers=auth(token), json=present)
            assert response.status == status

        await change(studio.secret, 409)
        await studio.command(studio.secret, {"op": "take", "id": report.id})
        await change(studio.wall_key, 401)
        await change(bystander.ticket, 400)
        assert (await public.post("/api/action", headers=auth(studio.secret), json=present)).status == 403
        assert "review" not in studio.wall()[0]
        await change(studio.secret, 200)
        await on_air("run", {8: report.point.first, 4: studio.inspection.frame})
        await studio.command(studio.secret, {"op": "jump"})
        assert report.point.first != studio.inspection.frame
        await on_air("run", {8: report.point.first, 4: studio.inspection.frame})
        await studio.command(studio.secret, {"op": "test", "id": report.id})
        await on_air("patch", {5: report.screens["original"], 6: report.screens["patched"]})
        await studio.command(studio.secret, {"op": "control", "id": report.id})
        await on_air("tide", {5: report.screens["original"], 7: report.screens["cleared"]})
        state, frames = studio.view(bystander)
        assert "review" not in state and "presenting" not in state
        assert frames == {0: room.point.first}
        await studio.command(studio.secret, {"op": "back"})
        assert not studio.presenting and set(studio.wall()[1]) == {0, 1, 2, 3}
        await change(studio.secret, 409)


async def test_private_standalone_review_has_no_broadcast(studio):
    studio.archived = True
    async with client(studio, private=True) as private:
        for path in ("/wall", "/api/wall"):
            assert (await private.get(path)).status == 404
        response = await private.get("/api/state", headers=auth(studio.secret))
        assert response.status == 200
        assert "wall_key" not in await response.json()
