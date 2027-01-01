import asyncio
import secrets
import ssl
from types import SimpleNamespace

import aiohttp
import pytest
from aiohttp import web

from tools.launcher import accounts_fixture as fx
from tools.launcher import players

from .access import COOKIE, Access, Disconnected, Gateway, Refused
from .fixtures import authorized
from .login import player_origin, temporary_session


def test_private_link_never_contains_an_arbitrary_destination():
    token = secrets.token_urlsafe(32)
    for url in ("http://localhost:7929/#", "http://127.0.0.1:7929/?view=vm#"):
        access = Access.bookmark(url + token)
        assert access.token == token and token not in repr(access)
    for prefix in (
        "http://127.0.0.1:7929.evil/#",
        "http://localhost:7929@evil/#",
        "http://remote/#",
        "http://127.0.0.1:99999/#",
        "http://localhost:7929/?token=",
        "https://example.com/#",
        "http://localhost:7929/path/#",
        "http://[::1]:7929/#",
        "file:///#",
    ):
        with pytest.raises(Refused) as failure:
            Access.bookmark(prefix + token)
        assert token not in str(failure.value)
    with pytest.raises(Refused):
        Access("http://localhost:7929", token, account=True)


def test_temporary_cookie_policy():
    origin = player_origin("https://example.com/")
    cookie = dict(
        name=COOKIE,
        domain="example.com",
        path="/",
        httpOnly=True,
        secure=True,
        sameSite="Lax",
        expires=-1,
        value=secrets.token_urlsafe(32),
    )
    assert temporary_session(origin, [cookie]).account
    for bad in [
        {"name": "other"},
        {"domain": ".example.com"},
        {"path": "/account"},
        {"httpOnly": False},
        {"secure": False},
        {"sameSite": "None"},
        {"expires": 9999999999},
    ]:
        with pytest.raises(Refused):
            temporary_session(origin, [{**cookie, **bad}])
    for address in (
        "http://localhost",
        "https://name@example.com",
        "https://example.com/invite#dummy",
        "https://wrong/path",
        "https://wrong?x=y",
        "file:///",
    ):
        with pytest.raises(Refused):
            player_origin(address)


async def test_verified_tls_and_filtered_catalog():
    async with fx.stack(frame=b"x") as stack:
        access = await authorized(stack, "alice", games=("slipstream",))
        with pytest.raises(aiohttp.ClientConnectorCertificateError):
            async with Gateway(access):
                pytest.fail("Untrusted certificate accepted")
        async with Gateway(access, ca=stack.ca) as api:
            assert api.ssl.verify_mode == ssl.CERT_REQUIRED and api.ssl.check_hostname
            games = await api.games("av1", 60, "balanced")
            assert list(games) == ["slipstream"]
            with pytest.raises(Refused):
                await api._api("/api/standby", {"id": "range", "enabled": True})
            command = await api.prepare(games["slipstream"])
            async with api.attach(games["slipstream"], command) as (ws, session):
                assert await fx.frame(ws)
            resume = await api.resume(games["slipstream"], session)
            assert resume == {"sid": session.sid, "lastViewer": session.viewer}
            async with api.attach(games["slipstream"], resume) as (ws, again):
                assert await fx.frame(ws)
                assert again.sid == session.sid and again.viewer != session.viewer
        async with fx.Browser(stack) as outsider:
            assert not stack.accounts.resolve(access.token)
            assert (await outsider.refresh()).status == 401


async def test_owner_authorization_and_redirects_never_forward_credentials(unused_tcp_port):
    port = unused_tcp_port
    origin = f"http://127.0.0.1:{port}"
    access = Access(origin, secrets.token_urlsafe(32))
    reached = False

    async def redirect(request):
        if request.path.startswith("/api/"):
            assert request.headers["Authorization"] == "Bearer " + access.token
        else:
            assert "Authorization" not in request.headers
        assert request.headers["Origin"] == origin
        raise web.HTTPFound("/other")

    async def other(request):
        nonlocal reached
        reached = True
        return web.Response()

    app = web.Application()
    app.router.add_get("/api/library", redirect)
    app.router.add_get("/stream/ready", redirect)
    app.router.add_get("/other", other)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", port).start()
        async with Gateway(access) as api:
            with pytest.raises(Refused):
                await api.games("av1", 60, "balanced")
            with pytest.raises(Refused):
                async with api.attach(None, {}):
                    pytest.fail("Redirected")
        assert not reached
    finally:
        await runner.cleanup()


async def test_exclusive_viewer_transfer_and_cross_player_rejection():
    async with fx.stack(frame=b"x") as stack:
        async with (
            Gateway(await authorized(stack, "alice", games=("range",)), ca=stack.ca) as a,
            Gateway(await authorized(stack, "alice"), ca=stack.ca) as b,
            Gateway(await authorized(stack, "bob", games=("range",)), ca=stack.ca) as other,
        ):

            async def selected(client):
                return (await client.games("av1", 60, "balanced"))["range"]

            game = await selected(a)
            async with a.attach(game, await a.prepare(game)) as (first, previous):
                assert await fx.frame(first)
                active = await selected(b)
                with pytest.raises(Refused):
                    await b.prepare(active)
                with pytest.raises(Refused):
                    await b.prepare(active, confirm=lambda: False)
                with pytest.raises(Disconnected) as busy:
                    async with b.attach(game, {"sid": previous.sid}):
                        pytest.fail("Double attachment")
                assert busy.value.code == 4009
                move = await b.prepare(active, confirm=lambda: True)
                with pytest.raises(Disconnected) as denied:
                    async with other.attach(await selected(other), move):
                        pytest.fail("Cross-player move")
                assert denied.value.code == 4004
                closing = asyncio.create_task(fx.closed(first))
                async with b.attach(active, move) as (second, moved):
                    assert await closing == 4010
                    assert await fx.frame(second)
                    assert moved.sid == previous.sid
                    with pytest.raises(Refused):
                        await a.prepare(active, confirm=lambda: True)
                    with pytest.raises(Refused):
                        await a.resume(game, previous)
                    with pytest.raises(Disconnected):
                        async with a.attach(active, move):
                            pytest.fail("Stale transfer")
                    assert await fx.frame(second)


async def test_revocation_while_attached_and_wrong_first_message():
    async with fx.stack(frame=b"x") as stack:
        access = await authorized(stack, "alice", games=("range",))
        async with Gateway(access, ca=stack.ca) as api:
            game = (await api.games("h264", 60, "balanced"))["range"]
            command = await api.prepare(game)
            real = api.secret
            api.secret = "invalid"
            with pytest.raises(Disconnected) as denied:
                async with api.attach(game, command):
                    pytest.fail("Bad first message")
            assert denied.value.code == 1008
            api.secret = real
            async with api.attach(game, command) as (ws, _):
                assert await fx.frame(ws)
                player = stack.accounts.resolve(access.token).user.id
                assert stack.accounts.revoke_user(player)
                assert await fx.closed(ws) == 4401
            with pytest.raises(Refused):
                await api.games("h264", 60, "balanced")


def test_malformed_library_state_never_selects_a_desktop():
    from .access import catalog, document
    from .protocol import ProtocolError

    for data in (b"[]", b"null", b"{", b"\xff"):
        with pytest.raises(ProtocolError):
            document(data)
    with pytest.raises(ProtocolError):
        catalog({"fastPlay": True, "apps": None}, "av1", 60, "balanced")
    data = {
        "fastPlay": True,
        "apps": [{"id": "desktop"}, {"id": "game"}],
        "standby": {"game": {"phase": "off", "height": 1080}},
        "rates": {"1080": {"60": {"balanced": 18}}},
    }
    assert list(catalog(data, "av1", 60, "balanced")) == ["game"]


def test_private_input_pipe_does_not_supply_move_consent(monkeypatch, capsys):
    import io
    import sys

    from .login import private_line

    secret = secrets.token_urlsafe(32)
    monkeypatch.setattr(sys, "stdin", io.StringIO(secret + "\nMOVE\n"))
    assert private_line("", stdin=True) == secret
    assert capsys.readouterr() == ("", "")


async def test_simulation_cannot_inspect_or_retire_host_player_units(monkeypatch):
    scans, stops = [], []

    def host_units(*_):
        scans.append(True)
        return []

    async def stop(*args):
        stops.append(True)

    monkeypatch.setattr(players, "RUNTIME", SimpleNamespace(glob=host_units))
    monkeypatch.setattr(players.server, "run", stop)
    async with fx.stack(frame=b"x") as stack:
        await authorized(stack, "alice", games=("range",))
    assert not scans and not stops


async def test_paused_between_resume_check_and_attach_cannot_revive_an_old_viewer():
    async with fx.stack(frame=b"x") as stack:
        async with (
            Gateway(await authorized(stack, "alice", games=["range"]), ca=stack.ca) as a,
            Gateway(await authorized(stack, "alice"), ca=stack.ca) as b,
        ):
            game = (await a.games("av1", 60, "balanced"))["range"]
            async with a.attach(game, await a.prepare(game)) as (ws, first):
                assert await fx.frame(ws)
            delayed = await a.resume(game, first)
            # Another authorized screen can play, then leave, while a
            # reconnect command sits in transit. No concurrent viewer remains.
            paused = (await b.games("av1", 60, "balanced"))["range"]
            assert await b.prepare(paused) == delayed
            async with b.attach(paused, await b.prepare(paused)) as (ws, second):
                assert await fx.frame(ws)
            current = await b.resume(paused, second)
            with pytest.raises(Disconnected) as stale:
                async with a.attach(game, delayed):
                    pytest.fail("Stale reconnect resumed a newer paused session")
            assert stale.value.code == 4004
            async with b.attach(paused, current) as (ws, _):
                assert await fx.frame(ws)
