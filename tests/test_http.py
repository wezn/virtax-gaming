"""Contract tests for our two listeners, run entirely on ephemeral loopback ports."""

import asyncio
import io
import json
import random
import zlib
from contextlib import asynccontextmanager

import pytest
from aiohttp import WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer
from PIL import Image, ImageChops

from serve.game import PPM_HEADER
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


async def test_pan_requires_a_capable_receiver_and_a_matching_reference(kit, monkeypatch):
    base = Image.frombytes("RGB", (1280, 720), random.Random(211).randbytes(1280 * 720 * 3))
    page = PPM_HEADER + base.tobytes()

    async def read(_):
        return page

    async def receive(ws, *, initial=False):
        if initial:
            await ws.send_str(kit.secret)
        async with asyncio.timeout(4):
            state = await ws.receive_json()
            assert state["updates"] == [0]
            data = await ws.receive_bytes()
            assert data.startswith(b"\0\x89PNG")
            return state.get("regions", {}).get("0"), data[1:]

    monkeypatch.setattr(kit.engine, "screen", read)
    await kit.source.refresh(final={"display_crc32": zlib.crc32(base.tobytes())})
    path = "/api/live?frames=png"
    async with (
        client(kit, private=True) as site,
        site.ws_connect(path + "&pan=1") as current,
        site.ws_connect(path) as older,
    ):
        for client_ws in (current, older):
            region, _ = await receive(client_ws, initial=True)
            assert region is None
        scrolled = ImageChops.offset(base, -13, 0)
        scrolled.paste((255, 255, 0), (608, 355, 620, 374))
        page = PPM_HEADER + scrolled.tobytes()
        await kit.source.refresh()
        region, crop = await receive(current)
        assert region["pan"] == [-13, 0] and region["gap"][0] == 0
        assert crop == kit.source.frame.png_patch
        # A viewer joining mid-move needs the full current picture first.
        async with site.ws_connect(path + "&pan=1") as late:
            for info, data in (await receive(older), await receive(late, initial=True)):
                assert info is None
                with Image.open(io.BytesIO(data)) as img:
                    assert img.tobytes() == scrolled.tobytes()

            # The late viewer has seen only the 13-pixel position. Subsequent
            # poses must be relative to that picture even if a pose is skipped.
            for shift in (18, 27):
                pose = ImageChops.offset(base, -shift, 0)
                pose.paste((255, 255, 0), (608, 355, 620, 374))
                page = PPM_HEADER + pose.tobytes()
                await kit.source.refresh()
                normal, _ = await receive(current)
                assert normal["pan"] == [-shift, 0]
                info, patch = await receive(late)
                assert info and info["pan"] == [13 - shift, 0] and not info["previous"]
                assert len(patch) < 80000
                assert (await receive(older))[0] is None

            # The next move can once again use the shared, verified landing.
            await kit.source.refresh(final={"display_crc32": zlib.crc32(pose.tobytes())})
            pose.putpixel((993, 375), (1, 2, 3))
            page = PPM_HEADER + pose.tobytes()
            await kit.source.refresh()
            for ws in (late, current):
                info, patch = await receive(ws)
                assert info == {"x": 993, "y": 375, "scale": 1, "previous": True}
                with Image.open(io.BytesIO(patch)) as image:
                    assert image.size == (1, 1) and image.getpixel((0, 0)) == (1, 2, 3)


async def test_late_sprite_updates_restore_the_join_picture_and_reset_after_a_missed_turn(kit, monkeypatch):
    source = kit.source
    board = Image.new("RGB", (1280, 720), (15, 20, 80))
    page = board.copy()

    async def read(_):
        return PPM_HEADER + page.tobytes()

    async def send(*, final=False):
        marker = {"display_crc32": zlib.crc32(page.tobytes())} if final else None
        await source.refresh(final=marker)

    async def check(ws, reference=None):
        async with asyncio.timeout(3):
            state = await ws.receive_json()
            packet = await ws.receive_bytes()
        assert state["updates"] == [0] and packet[0] == 0
        with Image.open(io.BytesIO(packet[1:])) as picture:
            if reference is None:
                assert "regions" not in state and picture.size == board.size
                assert picture.tobytes() == page.tobytes()
            else:
                info = state["regions"]["0"]
                assert not info["previous"] and "pan" not in info and info["scale"] == 1
                assert picture.width < 120 and picture.height < 80
                view = reference.copy()
                view.paste(picture, (info["x"], info["y"]))
                assert view.tobytes() == page.tobytes()

    monkeypatch.setattr(kit.engine, "screen", read)
    await send(final=True)
    async with client(kit, private=True) as site, site.ws_connect("/api/live?frames=png&pan=1") as ws:
        page.paste((155, 90, 60), (51, 100, 78, 121))
        await send()
        await ws.send_str(kit.secret)
        await check(ws)
        first = page.copy()
        for x in (80, 104, 51):
            page = board.copy()
            page.paste((155, 90, 60), (x, 100, x + 27, 121))
            await send()
            await check(ws, first)

        # A different shared start which this socket never saw invalidates
        # the temporary reference. Send the current view in full exactly once.
        with monkeypatch.context() as delay:
            delay.setattr(source, "changed", lambda: None)
            page = Image.new("RGB", board.size, (10, 11, 12))
            await send(final=True)
        page.putpixel((8, 8), (7, 9, 100))
        await send()
        await check(ws)
        second = page.copy()
        page.putpixel((9, 9), (43, 65, 87))
        await send()
        await check(ws, second)


async def test_native_stream_keeps_a_verified_base_through_skips_reconnects_and_landing(kit, monkeypatch):
    source = kit.source
    original = await kit.engine.screen(source.name)
    page = original

    async def read(_):
        return page

    monkeypatch.setattr(kit.engine, "screen", read)

    async def picture(ws, *, base=None, previous=False):
        async with asyncio.timeout(3):
            update = await ws.receive_json()
            assert update["updates"] == [0]
            packet = await ws.receive_bytes()
        assert packet[0] == 0 and packet[1:9] == b"\x89PNG\r\n\x1a\n"
        with Image.open(io.BytesIO(packet[1:])) as img:
            if base is None:
                assert "regions" not in update and img.size == (1280, 720)
                decoded = img.copy()
            else:
                assert img.size == (1, 1)
                decoded = base.copy()
                region = update["regions"]["0"]
                assert region["scale"] == 1 and region["previous"] is previous
                decoded.paste(img, (region["x"], region["y"]))
        assert PPM_HEADER + decoded.tobytes() == page
        return decoded

    async with (
        client(kit, private=True) as site,
        site.ws_connect("/api/live?frames=png") as live,
        site.ws_connect("/api/live") as legacy,
    ):
        for ws in (live, legacy):
            await ws.send_str(kit.secret)
        base = await picture(live)
        assert (await legacy.receive_json())["updates"] == [0]
        assert await legacy.receive_bytes() == b"\0" + source.frame.jpeg

        # Two different single-pixel changes. Dropping an intermediate update
        # must not leave it visible or lose pixels outside the legacy 2x grid.
        for offset in (len(PPM_HEADER), len(original) - 1):
            page = original[:offset] + bytes([original[offset] ^ 1]) + original[offset + 1 :]
            await source.refresh()
            await picture(live, base=base)
            assert "regions" not in await legacy.receive_json()
            assert await legacy.receive_bytes() == b"\0" + source.frame.jpeg

        async with site.ws_connect("/api/live?frames=png") as reconnect:
            await reconnect.send_str(kit.secret)
            landed = await picture(reconnect)
            count = source.frames
            await source.refresh(final={"display_crc32": zlib.crc32(page[len(PPM_HEADER) :])})
            assert source.frames == count
            # Both clients now have the same reference, even though only one
            # saw the preceding poses. No second download of the landing.
            resting = page
            page = page[:-5] + bytes([page[-5] ^ 1]) + page[-4:]
            await source.refresh()
            await picture(live, base=landed, previous=True)
            await picture(reconnect, base=landed)

            # A blocked hop lands back on its starting pixels.
            page = resting
            await source.refresh(final={"display_crc32": zlib.crc32(page[len(PPM_HEADER) :])})
            await picture(live, base=landed)
            await picture(reconnect, base=landed)

            # A busy writer can miss an entire turn, including the landing.
            # The next region depends on pixels neither client has received.
            with monkeypatch.context() as delay:
                delay.setattr(source, "changed", lambda: None)
                page = page[:-8] + bytes([page[-8] ^ 1]) + page[-7:]
                await source.refresh(final={"display_crc32": zlib.crc32(page[len(PPM_HEADER) :])})
            page = page[:-2] + bytes([page[-2] ^ 1]) + page[-1:]
            await source.refresh()
            await picture(live)
            await picture(reconnect)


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


async def test_stream_count_waits_for_the_whole_picture_and_excludes_rotated_connections(studio, room):
    gate = Gateway(studio, origins=set())
    event, stalled, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
    event.set()

    class SlowDisplay:
        closed = False
        images = 0

        async def send_json(self, data):
            assert "stream_views" not in data

        async def send_bytes(self, image):
            self.images += 1
            if self.images == len(room.seats) + 1:
                stalled.set()
                await finish.wait()
                self.closed = True

    task = asyncio.create_task(gate.push(SlowDisplay(), studio.wall_key, event, True))
    await asyncio.wait_for(stalled.wait(), 3)
    assert not studio.ops.stream_views
    studio.rekey("wall", lambda _: None)
    finish.set()
    await asyncio.wait_for(task, 3)
    assert not studio.ops.stream_views and studio.ops.stats()["stream_views"] == 0


async def test_stream_counts_are_private_and_disconnects_are_removed(studio, room):
    guest = room.admit(room.invite, None)
    async with client(studio, private=True) as admin:
        async with admin.ws_connect("/api/wall") as wall:
            data, _ = await initial(wall, studio.wall_key)
            assert "stream_views" not in data
            assert studio.ops.summary()["stream_views"] == 1
            assert "ptm_stream_views 1.0" in studio.ops.prometheus().decode()
            private = await (await admin.get("/api/state", headers=auth(studio.secret))).json()
            player = await (await admin.get("/api/state", headers=auth(guest.ticket))).json()
            assert private["stream_views"] == 1 and "stream_views" not in player
            async with admin.ws_connect("/api/wall") as second:
                await initial(second, studio.wall_key)
                assert studio.ops.summary()["stream_views"] == 2
        changed = asyncio.Event()
        studio.events.add(changed)
        try:
            async with asyncio.timeout(3):
                while studio.ops.stream_views:
                    changed.clear()
                    await changed.wait()
        finally:
            studio.events.discard(changed)
        assert "ptm_stream_views 0.0" in studio.ops.prometheus().decode()


async def test_lobby_spectators_cannot_exhaust_entry_or_game_requests(studio, room):
    await studio.command(studio.secret, {"op": "lobby", "action": "open"})
    await studio.command(
        studio.secret,
        {
            "op": "lobby",
            "action": "list",
            "lobby": studio.lobby.id,
            "room": room.access.id,
            "invite": room.invite,
        },
    )
    gate = Gateway(studio, origins=set(), viewer_only=True)
    for window in gate.lobby_limits.values():
        window.count = 1
        window.seconds = 60
    async with TestClient(TestServer(gate.app)) as viewer:
        gate.origins.add(str(viewer.make_url("/")).rstrip("/"))
        key = studio.lobby.token
        page = auth(key)
        url = "/api/lobby"
        listing = room.access.listing
        for path in (url, url + "/poster/" + listing.id):
            assert (await viewer.get(path, headers=auth(new_key()))).status == 410
            assert (await viewer.get(path, headers=page)).status == 200
            response = await viewer.get(path, headers=page)
            assert response.status == 429 and int(response.headers["Retry-After"]) > 0
        select = {"id": listing.id}
        entry = await viewer.post(url + "/enter", headers=page, json=select)
        assert entry.status == 200 and not room.players
        blocked = await viewer.post(url + "/enter", headers=page, json=select)
        assert blocked.status == 429 and int(blocked.headers["Retry-After"]) > 0
        guest = await join(viewer, (await entry.json())["entry"])
        assert await join(viewer, listing.token, resume=guest["ticket"]) == guest
        metrics = studio.ops.prometheus().decode()
        for kind in ("poll", "poster", "enter"):
            for result in ("allowed", "limited"):
                assert f'ptm_lobby_requests_total{{kind="{kind}",result="{result}"}} 1.0' in metrics
        assert all(value not in metrics for value in (key, listing.id, listing.token, guest["ticket"]))


async def test_lobby_is_opt_in_and_authority_is_separate(studio, room):
    async with client(studio) as audience, client(studio, private=True) as local:
        creator = auth(studio.secret)

        async def control(action, **extra):
            request = {"op": "lobby", "action": action, **extra}
            result = await local.post("/api/action", headers=creator, json=request)
            return result.status

        async def state():
            return await (await local.get("/api/state", headers=creator)).json()

        assert (await audience.get("/lobby")).status == 200
        assert await control("open") == 200
        owner = (await state())["lobby"]
        key = owner["key"]
        params = {"lobby": owner["id"], "room": room.access.id}
        page = auth(key)
        for token in (room.invite, studio.secret, studio.wall_key, new_key()):
            assert (await audience.get("/api/lobby", headers=auth(token))).status == 410
        assert (await audience.get("/api/state", headers=page)).status == 401
        assert (await audience.post("/api/join", headers=page, json={})).status == 410
        assert (await (await audience.get("/api/lobby", headers=page)).json())["room"] is None
        assert await control("list", **params, invite="invalid") == 409
        assert await control("list", **params, invite=room.invite) == 200
        listing = (await (await audience.get("/api/lobby", headers=page)).json())["room"]
        assert listing["title"] == "Neon Quay" and listing["prompt"] == room.prompt
        assert listing["free"] == 3 and not room.players
        for private in (
            key,
            room.invite,
            room.point.name,
            studio.secret,
            studio.wall_key,
            room.access.listing.token,
        ):
            assert private not in json.dumps(listing)
        poster = "/api/lobby/poster/" + listing["id"]
        assert (await audience.get(poster, headers=creator)).status == 410
        assert await (await audience.get(poster, headers=page)).read() == room.point.first.jpeg
        select = {"id": listing["id"]}
        enter = "/api/lobby/enter"
        assert (await audience.post(enter, headers=page, json={})).status == 409
        entry = (await (await audience.post(enter, headers=page, json=select)).json())["entry"]
        assert entry not in (key, room.invite)
        assert not room.players
        guest = await join(audience, entry)
        private_state = await audience.get("/api/state", headers=auth(guest["ticket"]))
        assert key not in await private_state.text()
        assert (
            await audience.post(
                "/api/action",
                headers=auth(guest["ticket"]),
                json={"op": "lobby", "action": "close", **params},
            )
        ).status != 200
        assert await control("hide", **params) == 200
        assert (await audience.get(poster, headers=page)).status == 409
        assert (await audience.post(enter, headers=page, json=select)).status == 409
        assert (await audience.post("/api/join", headers=auth(entry), json={})).status == 410
        assert await join(audience, entry, resume=guest["ticket"]) == guest
        assert await join(audience, room.invite)
        assert await control("list", **params, invite=room.invite) == 200
        assert (await audience.post(enter, headers=page, json=select)).status == 409
        newer = room.access.listing.token
        assert newer != entry
        assert await control("close", **params) == 200
        assert (await audience.get("/api/lobby", headers=page)).status == 410
        assert (await audience.post("/api/join", headers=auth(newer), json={})).status == 410
        assert await control("open") == 200
        assert (await state())["lobby"]["key"] != key
        assert await control("close", **params) == 409


async def test_lobby_rechecks_access_and_never_follows_a_new_round(studio, room):
    await studio.command(studio.secret, {"op": "lobby", "action": "open"})
    link = studio.lobby
    async with client(studio) as audience:
        page = auth(link.token)

        async def show():
            await studio.command(
                studio.secret,
                {
                    "op": "lobby",
                    "action": "list",
                    "lobby": link.id,
                    "room": room.access.id,
                    "invite": room.invite,
                },
            )

        async def listing():
            return (await (await audience.get("/api/lobby", headers=page)).json())["room"]

        async def change(action):
            await studio.command(studio.secret, {"op": "access", "action": action, "room": room.access.id})

        await show()
        old = room.access.listing
        await change("pause")
        assert (await listing())["paused"]
        assert (await audience.post("/api/lobby/enter", headers=page, json={"id": old.id})).status == 409
        assert (await audience.post("/api/join", headers=auth(old.token), json={})).status == 409
        await change("resume")
        assert not (await listing())["paused"]
        await change("rotate")
        assert not await listing()
        assert (await audience.post("/api/join", headers=auth(old.token), json={})).status == 410
        await show()
        await change("private")
        assert not await listing()
        from serve.admission import Refused

        with pytest.raises(Refused):
            await show()
        await change("public")
        assert not await listing()
        await show()
        await studio.command(studio.secret, {"op": "end"})
        assert not await listing()
        await studio.command(studio.secret, {"op": "share", "private": True})
        assert not await listing()
        with pytest.raises(Refused):
            await show()
        assert studio.lobby == link


async def test_pending_socket_reserves_capacity_before_upgrade(studio, monkeypatch):
    from aiohttp import web

    gate = Gateway(studio, origins=set(), viewer_only=True)
    gate.socket_limit = 1
    opening = asyncio.Event()
    proceed = asyncio.Event()
    prepare = web.WebSocketResponse.prepare

    async def hold(ws, req):
        opening.set()
        await proceed.wait()
        return await prepare(ws, req)

    monkeypatch.setattr(web.WebSocketResponse, "prepare", hold)
    async with TestClient(TestServer(gate.app)) as client:
        gate.origins.add(str(client.make_url("/")).rstrip("/"))
        async with asyncio.timeout(4):
            first = asyncio.ensure_future(client.ws_connect("/api/live"))
            await opening.wait()
            try:
                assert gate.pending == len(gate.sockets) == 1
                with pytest.raises(WSServerHandshakeError) as info:
                    await client.ws_connect("/api/live")
                assert info.value.status == 429
            finally:
                proceed.set()
            ws = await first
            await ws.send_str(new_key())
            assert await ws.receive_json() == {"ended": True}
            await ws.close()
    assert gate.pending == 0 and not gate.sockets


async def test_creator_http_and_socket_updates_share_order_but_viewers_cannot_observe_it(studio, room):
    async with client(studio, private=True) as local, client(studio) as guest:
        before = await (await local.get("/api/state", headers=auth(studio.secret))).json()
        async with local.ws_connect("/api/live") as creator:
            data, _ = await initial(creator, studio.secret)
            after = await (await local.get("/api/state", headers=auth(studio.secret))).json()
            assert before["revision"] < data["revision"] < after["revision"]
            player = await join(guest, room.invite)
            update = await creator.receive_json()
            assert update["revision"] > after["revision"]
            token = player["ticket"]
            assert "revision" not in await (await guest.get("/api/state", headers=auth(token))).json()
            async with guest.ws_connect("/api/live") as ws:
                assert "revision" not in (await initial(ws, token))[0]


async def test_a_slow_writer_receives_the_latest_frame_without_blocking_other_inputs(studio, room):
    a, b = [room.admit(room.invite, None) for _ in range(2)]
    event, stalled, resume, latest = (asyncio.Event() for _ in range(4))
    gate = Gateway(studio, origins=set(), viewer_only=True)
    packets = []
    images = []

    class Slow:
        closed = False

        async def send_json(self, data):
            packets.append(data)

        async def send_bytes(self, raw):
            images.append(raw)
            if len(images) == 1:
                stalled.set()
                await resume.wait()
            else:
                latest.set()
                self.closed = True

    studio.events.add(event)
    task = asyncio.create_task(gate.push(Slow(), a.ticket, event, False))
    try:
        async with asyncio.timeout(6):
            event.set()
            await stalled.wait()
            await asyncio.gather(
                studio.command(a.ticket, {"op": "dash", "power": 85}),
                studio.command(b.ticket, {"op": "dash", "power": 55}),
            )
            assert room.seats[1].game.state["outcome"] == "blocked"
            resume.set()
            await latest.wait()
            await task
    finally:
        studio.events.discard(event)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert len(packets) == len(images) == 2
    assert images[-1][1:] == room.seats[0].game.frame.jpeg
    assert packets[-1]["room"]["game"]["sha"] == room.seats[0].game.frame.sha
