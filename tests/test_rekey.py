import asyncio
import json
from contextlib import AsyncExitStack

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_http import auth, client, initial

from serve.http import Gateway
from serve.room import Refused


async def test_replace_links_revokes_live_sockets_and_preserves_private_games(studio, room):
    published = []
    gate = Gateway(studio, origins=set())
    gate.publish_key = published.append
    owner, wall, invite = studio.secret, studio.wall_key, room.invite
    await studio.command(owner, {"op": "lobby", "action": "open"})
    lobby = studio.lobby
    unused = await studio.command(owner, {"op": "access", "action": "pass", "room": room.access.id})
    players = [room.admit(invite, None) for _ in range(4)]
    p, waiter = players[0], players[-1]
    await studio.command(p.ticket, {"op": "dash", "power": 85})
    before = studio.view(p)[1]
    async with (
        client(studio) as guest,
        TestClient(TestServer(gate.app)) as local,
        AsyncExitStack() as stack,
    ):
        gate.origins.add(str(local.make_url("/")).rstrip("/"))

        async def rotate(key, scope, code=200):
            r = await local.post("/api/rekey", json={"scope": scope}, headers=auth(key))
            assert r.status == code
            if code == 200:
                assert await r.json() == {"ok": True}

        async def connect(path, key):
            ws = await stack.enter_async_context(local.ws_connect("/api/" + path))
            await initial(ws, key)
            return ws

        assert (await guest.post("/api/rekey", json={"scope": "all"}, headers=auth(owner))).status == 404
        await rotate(owner, "no", 400)
        await rotate(p.ticket, "all", 403)
        await rotate(wall, "all", 401)
        admin = await connect("live", owner)
        old = await connect("wall", wall)
        assert (await admin.receive_json(timeout=3))["stream_views"] == 1
        await rotate(owner, "wall")
        assert await old.receive_json(timeout=3) == {"ended": True}
        assert studio.wall_key != wall and not published and studio.secret == owner
        assert room.invite == invite and not room.access.paused and unused["pass"] in room.access.passes
        replaced = await admin.receive_json(timeout=3)
        assert replaced["wall_key"] == studio.wall_key and replaced["stream_views"] == 0
        updated = await connect("wall", studio.wall_key)
        assert (await admin.receive_json(timeout=3))["stream_views"] == 1
        await rotate(owner, "all")
        assert await updated.receive_json(timeout=3) == {"ended": True}
        assert await admin.receive_json(timeout=3) == {"ended": True}
        assert published == [studio.secret] and studio.secret != owner
        assert studio.lobby is None and not room.access.passes and room.access.paused
        assert (await guest.get("/api/lobby", headers=auth(lobby.token))).status == 410
        await rotate(owner, "all", 401)
        for key in (invite, unused["pass"]):
            assert (await guest.post("/api/join", headers=auth(key), json={})).status == 410
        assert room.admit(invite, waiter.ticket) is waiter
        assert list(room.waiting) == [waiter] and studio.view(p)[1] == before
        assert room.admit(invite, p.ticket) is p
        await studio.command(p.ticket, {"op": "report"})
        await studio.command(studio.secret, {"op": "take", "id": p.reported})
        assert studio.inspection.frame == before[0]
        for token in (owner, wall, studio.secret, studio.wall_key, invite, lobby.token):
            assert token not in json.dumps(studio.ops.summary())


async def test_publication_failure_and_slow_private_read(studio, room, monkeypatch):
    def fail(_):
        raise OSError("Storage unavailable")

    before = (studio.secret, studio.wall_key, room.invite)
    with pytest.raises(OSError):
        studio.rekey("all", fail)
    assert before == (studio.secret, studio.wall_key, room.invite)
    assert not room.access.paused
    with pytest.raises(Refused):
        studio.rekey({}, fail)

    loop = asyncio.get_running_loop()
    reading = asyncio.Event()
    release = asyncio.Event()

    def catalogue(options=None):
        loop.call_soon_threadsafe(reading.set)
        asyncio.run_coroutine_threadsafe(release.wait(), loop).result(5)
        return {"runs": [], "secret": "late read"}

    async with client(studio, private=True) as local:
        monkeypatch.setattr(studio.engine, "hardware", True)
        monkeypatch.setattr("serve.http.library.catalogue", catalogue)
        job = asyncio.create_task(local.get("/api/library", headers=auth(studio.secret)))
        await asyncio.wait_for(reading.wait(), 2)
        studio.rekey("all", lambda _: None)
        release.set()
        response = await job
        assert response.status == 401 and "late read" not in await response.text()
