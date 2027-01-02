"""The private library can be tested without starting systemd, X or any real game."""

import asyncio
import fcntl
import gzip
import json
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import ClientSession, UnixConnector, web
from aiohttp.test_utils import TestClient, TestServer

from tools.launcher import keyboard, server, session
from tools.launcher.library import App, Library, write
from tools.launcher.quality import RATES, options

HOST = {"Host": "localhost:7928"}
ORIGIN = {**HOST, "Origin": "http://localhost:7928"}
AUTH = {**ORIGIN, "Authorization": "Bearer test-key"}
SID = "1a2b3c4d5e6f7890"
OWNER = {"login": "gamer@example.test", "host": "machine.example.test:8445"}


@pytest.fixture
def library(tmp_path):
    path = tmp_path / "host.json"
    write(
        path,
        {
            "computer": "Game server",
            "steamapps": str(tmp_path),
            "instances": str(tmp_path),
            "default_instance": "default",
            "apps": [
                {
                    "id": "steam",
                    "name": "Steam",
                    "kind": "launcher",
                    "command": ["/bin/true", "private-arg"],
                },
                {"id": "prism", "name": "Prism", "kind": "launcher", "command": ["/bin/true"]},
                {"id": "minecraft", "name": "Minecraft", "command": ["/bin/true"]},
                {"id": "range", "name": "Range", "command": ["/bin/true"], "on_stop": "/bin/true"},
            ],
        },
    )
    return Library(path, tmp_path / "shelf.json")


def test_library_discovery_and_fixed_arg_lists(library, tmp_path):
    (tmp_path / "appmanifest_620.acf").write_text('"name" "Portal 2"')
    (tmp_path / "appmanifest_1.acf").write_text('"name" "Steam Linux Runtime 3.0"')
    (tmp_path / "appmanifest_-bad.acf").write_text('"name" "Ignored"')
    for folder in ("default", "private pack", "-option"):
        path = tmp_path / folder
        path.mkdir()
        (path / "instance.cfg").write_text("name=My instance\n")
    apps = library.load()[1]
    assert apps["steam-620"].command == ("/bin/true", "private-arg", "-applaunch", "620")
    assert apps["minecraft"].command == ("/bin/true", "-l", "default")
    assert [a.command for k, a in apps.items() if k.startswith("mc-")] == [
        ("/bin/true", "-l", "private pack")
    ]
    assert all(a.uses_prism for k, a in apps.items() if k in ("prism", "minecraft") or k.startswith("mc-"))
    assert not apps["steam"].uses_prism and not apps["range"].uses_prism
    assert "steam-1" not in apps and "steam--bad" not in apps
    public = json.dumps(library.describe())
    for private in ("private-arg", "/bin/true", "private pack", "on_stop", "command"):
        assert private not in public


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("curl"), reason="Linux launcher and curl")
async def test_prism_browser_click_keeps_the_url_private(library, monkeypatch, tmp_path):
    # Use a short pathname for the Unix socket. No X server, user profile,
    # browser or outbound connection is needed.
    monkeypatch.setattr(session, "DATA", tmp_path)
    monkeypatch.setattr(session, "STATE", tmp_path)
    monkeypatch.setattr(session.Desktop, "check", lambda self: (1920, 1080))
    with tempfile.TemporaryDirectory() as directory:
        monkeypatch.setattr(session, "PLAY", Path(directory))
        desktop = session.Desktop(SID, library.load()[1]["minecraft"], 0, 60)
        desktop.publish()
        assert json.loads((Path(directory) / "current.json").read_text())["prism"]
        viewer = desktop.viewer = Mock(closed=False, send_bytes=AsyncMock())
        requests = []

        async def capture(request):
            requests.append((request.raw_path, await request.read()))
            return await desktop.sign_in(request)

        app = web.Application()
        app.router.add_post("/sign-in", capture)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.UnixSite(runner, desktop.socket).start()
        try:
            for url in (
                "https://login.microsoftonline.com/consumers/oauth2/v2.0/authorize?state=private",
                "https://www.microsoft.com/link?otc=private",
                "https://www.microsoft.com/link",
            ):
                command = ["/usr/bin/env", "-u", "DISPLAY", "BROWSER=/bin/false", "xdg-open", url]
                child = await desktop.spawn(command, "test.log")
                assert await child.wait() == 0
                assert (tmp_path / "test.log").read_bytes() == b""
                assert requests.pop() == ("/sign-in", b"")
                viewer.send_bytes.assert_awaited_once_with(b"\x03")
                viewer.send_bytes.reset_mock()
            desktop.viewer = None
            assert (await desktop.sign_in(None)).status == 204
            viewer.send_bytes.assert_not_awaited()
        finally:
            await runner.cleanup()


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("flock"), reason="Linux launcher and flock")
def test_prism_firefox_uses_a_temporary_private_profile(tmp_path):
    config = tmp_path / "config" / "virtax-gaming"
    config.mkdir(parents=True)
    (config / "use-firefox").touch()
    firefox = tmp_path / "firefox"
    firefox.write_text(
        """#!/bin/sh
set -eu
test "$1" = --new-instance && test "$2" = --profile || exit 1
test "$3" = "$HOME/browser"
test "$4" = --private-window
test "$5" = "https://login.microsoftonline.com/consumers/oauth2/v2.0/authorize?state=private&test=1"
test -f "$3/user.js"
test "$(stat -c %a "$HOME")" = 700
echo "$HOME" >> "$XDG_RUNTIME_DIR/opened"
echo "private browser output" >&2
"""
    )
    firefox.chmod(0o700)
    env = {
        "PATH": "/usr/bin:/bin",
        "DISPLAY": ":123",
        "XDG_CONFIG_HOME": str(config.parent),
        "XDG_RUNTIME_DIR": str(tmp_path),
        "VIRTAX_PRISM_SOCKET": str(tmp_path / "unused.sock"),
        "VIRTAX_PRISM_FIREFOX": str(firefox),
    }

    def click():
        child = subprocess.run(
            [
                session.ROOT / "tools/launcher/prism/xdg-open",
                "https://login.microsoftonline.com/consumers/oauth2/v2.0/authorize?state=private&test=1",
            ],
            env=env,
            capture_output=True,
            check=True,
            timeout=5,
        )
        assert child.stdout == child.stderr == b""

    with (tmp_path / "prism-firefox.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        click()
        assert not (tmp_path / "opened").exists()
    click()
    click()
    first, second = (tmp_path / "opened").read_text().splitlines()
    assert first != second
    for path in (first, second):
        assert Path(path).parent == tmp_path and not Path(path).exists()


@pytest.mark.skipif(not shutil.which("gio") or not shutil.which("flock"), reason="Linux URI handlers")
def test_prism_firefox_returns_only_microsoft_callbacks_to_the_game_profile(tmp_path):
    home = tmp_path / "game profile"
    config = home / ".config/virtax-gaming"
    config.mkdir(parents=True)
    (config / "use-firefox").touch()
    launcher = config / "prism"
    launcher.write_text(
        """#!/bin/sh
set -eu
test "$#" = 1
test "$PWD" = "$HOME"
test "$XDG_CONFIG_HOME" = "$HOME/.config"
test "$XDG_DATA_HOME" = "$HOME/.local/share"
test "$XDG_CACHE_HOME" = "$HOME/.cache"
printf '%s' "$1" > "$HOME/received"
"""
    )
    launcher.chmod(0o700)
    firefox = tmp_path / "firefox"
    firefox.write_text(
        """#!/bin/sh
set -eu
gio mime x-scheme-handler/prismlauncher | grep -q virtax-prism.desktop
for uri in 'prismlauncher://install?pack=foo' 'prismlauncher://oauth/microsoft-other?code=1' '-l'; do
    if virtax-prism-callback "$uri"; then exit 1; fi
done
gio open "$TEST_CALLBACK"
# GIO launches the handler asynchronously.
for i in $(seq 1 100); do
    [ -s "$XDG_RUNTIME_DIR/game profile/received" ] && exit 0
    sleep 0.02
done
exit 1
"""
    )
    firefox.chmod(0o700)
    scripts = session.ROOT / "tools/launcher/prism"
    callback = "prismlauncher://oauth/microsoft?code=dummy%2Bdata&state=private"
    child = subprocess.run(
        [
            scripts / "xdg-open",
            "https://login.microsoftonline.com/consumers/oauth2/v2.0/authorize"
            "?redirect_uri=prismlauncher%3A%2F%2Foauth%2Fmicrosoft&state=private",
        ],
        env={
            "HOME": str(home),
            "PATH": f"{scripts}:/usr/bin:/bin",
            "DISPLAY": ":123",
            "XDG_CONFIG_HOME": str(config.parent),
            "XDG_RUNTIME_DIR": str(tmp_path),
            "VIRTAX_PRISM_SOCKET": str(tmp_path / "unused.sock"),
            "VIRTAX_PRISM_FIREFOX": str(firefox),
            "TEST_CALLBACK": callback,
        },
        capture_output=True,
        check=True,
        timeout=6,
    )
    assert child.stdout == child.stderr == b""
    assert (home / "received").read_text() == callback
    assert not (config.parent / "mimeapps.list").exists()
    assert not list(tmp_path.glob("prism-firefox.????????"))


def test_shortcuts_are_data_and_favorites_persist(library):
    for number in ("", "/tmp/app", "2 -login", "-help", "0", "4294967296", 123):
        with pytest.raises(ValueError, match="Steam App ID"):
            library.edit({"shortcut": number, "name": "A"})
    library.edit({"shortcut": "42", "name": "Play me"})
    library.edit({"favorite": "steam-42", "enabled": True})
    library.edit({"played": "steam-42"})
    library.edit({"played": "steam-42"})
    restored = Library(library.config, library.state)
    assert restored.describe()["favorites"] == restored.describe()["recent"] == ["steam-42"]
    assert not library.state.stat().st_mode & 0o077
    assert restored.load()[1]["steam-42"].command[-2:] == ("-applaunch", "42")
    with pytest.raises(ValueError):
        restored.edit({"remove": "prism"})
    restored.edit({"remove": "steam-42"})
    assert not library.describe()["favorites"] and not library.describe()["recent"]
    assert "steam-42" not in library.load()[1]


@pytest.mark.parametrize(
    "patch",
    [
        {"id": "../bad"},
        {"profile": "../bad"},
        {"command": "game"},
        {"command": ["relative"]},
        {"cover": "../../secret.jpg"},
        {"icon": "file.html"},
        {"action": ["script"]},
        {"on_stop": "/bin/sh -c bad"},
    ],
)
def test_reject_unsafe_host_entries(patch):
    with pytest.raises(ValueError):
        App.parse({"id": "app", "name": "Example", "command": ["/bin/true"], **patch})


def test_preferences_cannot_choose_a_program(library):
    write(library.state, {"favorites": [], "recent": [], "shortcuts": {"1;echo nope": "Game"}})
    with pytest.raises(ValueError, match="Steam App ID"):
        library.load()


async def test_compress_only_whole_public_text_assets(library):
    sessions = server.Sessions()
    sessions.current = Mock(return_value=None)
    app = server.application(7928, "test-key", OWNER, library=library, sessions=sessions)
    accept = {**HOST, "Accept-Encoding": "deflate, GZip, br"}
    async with TestClient(TestServer(app), auto_decompress=False) as client:
        for filename in ("index.html", "launcher.css", "launcher.js", "virtax.svg"):
            compressed = await client.get("/" + filename, headers=accept)
            assert compressed.status == 200
            assert compressed.headers["Content-Encoding"] == "gzip"
            assert compressed.headers["Vary"] == "Accept-Encoding"
            assert compressed.headers["Cache-Control"] == "private, no-store"
            data = await compressed.read()
            raw = (server.WEB / filename).read_bytes()
            assert len(data) < len(raw)
            assert gzip.decompress(data) == raw

        for encodings in ("identity", "gzip;q=0, br", "xgzip"):
            plain = await client.get("/launcher.js", headers={**HOST, "Accept-Encoding": encodings})
            assert plain.headers["Vary"] == "Accept-Encoding"
            assert "Content-Encoding" not in plain.headers
            assert await plain.read() == (server.WEB / "launcher.js").read_bytes()
        partial = await client.get("/launcher.js", headers={**accept, "Range": "bytes=0-9"})
        assert partial.status == 206 and "Content-Encoding" not in partial.headers
        assert await partial.read() == (server.WEB / "launcher.js").read_bytes()[:10]
        for path in ("/manrope-latin-wght-normal.woff2", "/api/status", "/api/library"):
            response = await client.get(path, headers={**AUTH, **accept})
            assert response.status == 200 and "Content-Encoding" not in response.headers


async def test_art_only_serves_the_configured_file(library, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "DATA", tmp_path)
    folder = tmp_path / "art"
    folder.mkdir()
    config = json.loads(library.config.read_text())
    config["apps"][0]["icon"] = "studio.svg"
    write(library.config, config)
    image = folder / "studio.svg"
    image.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"/>')
    other = folder / "other.svg"
    other.write_bytes(b"not selected")
    (folder / "studio.svg.gz").write_bytes(gzip.compress(other.read_bytes()))

    app = server.application(7928, "test-key", library=library)
    async with TestClient(TestServer(app)) as client:
        path = "/art/studio.svg"
        response = await client.get(path, headers={**AUTH, "Accept-Encoding": "gzip"})
        assert response.status == 200 and response.content_type == "image/svg+xml"
        assert "Content-Encoding" not in response.headers
        assert "Content-Disposition" not in response.headers
        assert await response.read() == image.read_bytes()
        assert (await client.get("/art/other.svg", headers=AUTH)).status == 404
        assert (await client.get("/art/studio.svg.gz", headers=AUTH)).status == 404
        image.unlink()
        for link in (image.symlink_to, image.hardlink_to):
            link(other)
            assert (await client.get(path, headers=AUTH)).status == 404
            image.unlink()
        image.write_bytes(b"repaired")
        assert await (await client.get(path, headers=AUTH)).read() == b"repaired"
        folder.rename(tmp_path / "moved")
        folder.symlink_to(tmp_path / "moved", target_is_directory=True)
        assert (await client.get(path, headers=AUTH)).status == 404


async def test_loopback_and_cross_origin_controls(library):
    sessions = server.Sessions()
    sessions.current = Mock(return_value=None)
    sessions.start = AsyncMock()
    request = {"id": "range", "height": 1080, "fps": 60}
    app = server.application(7928, "test-key", OWNER, library=library, sessions=sessions)
    async with TestClient(TestServer(app)) as client:
        page = await client.get("/", headers=HOST)
        assert page.status == 200 and "test-key" not in await page.text()
        assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
        assert (await client.get("/api/status", headers=HOST)).status == 401
        assert (await client.get("/api/keyboards", headers=HOST)).status == 401
        assert await (await client.get("/api/keyboards", headers=AUTH)).json() == keyboard.catalog()
        assert (await client.get("/art/steam.svg", headers=HOST)).status == 401
        spoof = {**HOST, "Tailscale-User-Login": OWNER["login"]}
        assert (await client.get("/api/status", headers=spoof)).status == 401
        assert (await client.get("/", headers={"Host": "attacker.test"})).status == 403
        for h in (HOST, {**AUTH, "Origin": "https://attacker.test"}, ORIGIN):
            assert (await client.post("/api/start", headers=h, json=request)).status in (401, 403)
        assert (await client.get("/stream/" + SID, headers=HOST)).status == 403
        for bad in (
            {"id": "host"},
            {"id": "/bin/sh"},
            {"fps": 999},
            {"height": 1234},
            {"height": 1440, "fps": 120},
            {"height": 2160, "fps": 60},
        ):
            r = await client.post("/api/start", headers=AUTH, json={**request, **bad})
            assert r.status in (400, 404)
        sessions.start.assert_not_awaited()
        assert (await client.post("/api/start", headers=AUTH, json=request)).status == 200
        sessions.start.assert_awaited_once_with("range", 1080, 60, "/bin/true")
        rates = (await (await client.get("/api/library", headers=AUTH)).json())["rates"]
        assert rates["1080"]["60"]["high"] == 32
        for h, fps in ((1080, 120), (2160, 30)):
            r = await client.post("/api/start", headers=AUTH, json={**request, "height": h, "fps": fps})
            assert r.status == 200
            sessions.start.assert_awaited_with("range", h, fps, "/bin/true")
        assert (await client.get("/owner.json", headers=AUTH)).status == 404
        assert (await client.post("/api/shelf", headers=AUTH, json={"played": "range"})).status == 400
        assert (await client.post("/api/start", headers=AUTH, data="plain")).status == 415


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="Tailscale Serve Unix proxy")
async def test_only_serve_owner_on_private_socket(library, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "PLAY", tmp_path)
    app = server.application(7928, "test-key", OWNER, library=library)
    path = str(tmp_path / "proxy.sock")
    runner = web.AppRunner(app)
    await runner.setup()
    await web.UnixSite(runner, path).start()
    h = {
        "X-Forwarded-Host": OWNER["host"],
        "X-Forwarded-Proto": "https",
        "Tailscale-User-Login": OWNER["login"],
    }
    url = "http://localhost/api/"
    try:
        async with ClientSession(connector=UnixConnector(path=path)) as client:
            assert (await client.get(url + "status", headers=h)).status == 200
            for change in (
                {"Tailscale-User-Login": "friend@example.test"},
                {"X-Forwarded-Host": "evil.test"},
                {"X-Forwarded-Proto": "http"},
            ):
                assert (await client.get(url + "status", headers={**h, **change})).status == 403
            assert (
                await client.get(url + "status", headers={"Authorization": "Bearer test-key"})
            ).status == 403
            data = {"favorite": "minecraft", "enabled": True}
            assert (await client.post(url + "shelf", headers=h, json=data)).status == 403
            h["Origin"] = "https://" + OWNER["host"]
            assert (await client.post(url + "shelf", headers=h, json=data)).status == 200
            assert library.describe()["favorites"] == ["minecraft"]
    finally:
        await runner.cleanup()


async def test_stream_auth_one_viewer_and_reconnect(library, monkeypatch):
    sessions = server.Sessions()
    sessions.current = Mock(return_value={"sid": SID, "height": 1080, "fps": 60})
    calls = []

    async def capture(ws, sid, settings):
        calls.append((sid, settings))
        await ws.send_bytes(b"frame")
        await ws.receive()

    monkeypatch.setattr(server, "bridge", capture)
    app = server.application(7928, "test-key", library=library, sessions=sessions)
    async with TestClient(TestServer(app)) as client:
        for sid, key, code in ((SID, "wrong", 1008), ("stale", "test-key", 4004)):
            async with client.ws_connect("/stream/" + sid, headers=ORIGIN) as ws:
                await ws.send_str(key)
                assert (await ws.receive()).data == code
        assert not calls
        async with client.ws_connect("/stream/" + SID, headers=ORIGIN) as ws:
            await ws.send_str("test-key")
            assert await ws.receive_bytes() == b"frame"
            status = await (await client.get("/api/status", headers=AUTH)).json()
            assert status["desktopInUse"] is True
            stop = await client.post("/api/stop", headers=AUTH, json={"sid": SID, "ifIdle": True})
            assert stop.status == 409 and "another screen" in (await stop.json())["error"]
            async with client.ws_connect("/stream/" + SID, headers=ORIGIN) as second:
                await second.send_str("test-key")
                assert (await second.receive()).data == 4009
        url = "/stream/" + SID + "?codec=h264&fps=30&quality=high"
        async with client.ws_connect(url, headers=ORIGIN) as resumed:
            await resumed.send_str("test-key")
            assert await resumed.receive_bytes() == b"frame"
        assert calls == [
            (SID, {"codec": "av1", "fps": 60, "quality": "balanced"}),
            (SID, {"codec": "h264", "fps": 30, "quality": "high"}),
        ]


async def test_player_stop_waits_for_its_close_and_serializes_reattachment(library, monkeypatch):
    sessions = server.Sessions()
    desktop = {"sid": SID, "height": 1080, "fps": 60}
    sessions.current = Mock(return_value=desktop)
    waiting, stopping, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class ObservedLock(asyncio.Lock):
        async def acquire(self):
            waiting.set()
            return await super().acquire()

    sessions.lock = ObservedLock()

    async def control(sid, method):
        assert sid == SID and method == "stop"
        stopping.set()
        await finish.wait()
        sessions.current.return_value = None

    async def capture(ws, sid, settings):
        await ws.send_bytes(b"frame")
        await ws.receive()

    sessions.control = control
    monkeypatch.setattr(server, "bridge", capture)
    app = server.application(7928, "test-key", library=library, sessions=sessions)
    url = "/stream/" + SID
    async with TestClient(TestServer(app)) as client, asyncio.timeout(5):
        async with client.ws_connect(url, headers=ORIGIN) as ws:
            await ws.send_str("test-key")
            assert await ws.receive_bytes() == b"frame"
            state = await (await client.get("/api/status", headers=AUTH)).json()
            stop = {"sid": SID, "lastViewer": state["session"]["lastViewer"]}
            assert "lastViewer" not in desktop
            # A stale tab which hasn't observed this attachment must not end it.
            stale = await client.post("/api/stop", headers=AUTH, json=stop | {"lastViewer": None})
            assert stale.status == 409 and not stopping.is_set()
            waiting.clear()
            pending = asyncio.create_task(client.post("/api/stop", headers=AUTH, json=stop))
            await waiting.wait()
            assert sessions.lock.locked() and not stopping.is_set()
        # WebSocket close has arrived. A reconnect must not slip between
        # the gateway's guard and the desktop shutdown completing.
        try:
            await stopping.wait()
            waiting.clear()
            async with client.ws_connect(url, headers=ORIGIN) as other:
                await other.send_str("test-key")
                await waiting.wait()
                finish.set()
                assert (await pending).status == 200
                assert (await other.receive()).data == 4004
        finally:
            finish.set()


async def test_ended_stream_cleanup_cannot_block_or_release_the_next_viewer(library, monkeypatch):
    sessions = server.Sessions()
    sessions.current = Mock(return_value={"sid": SID, "height": 1080, "fps": 60})
    next_sid = "b" * 16
    cleanup, finish, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def start(*args):
        sessions.current.return_value = {"sid": next_sid, "height": 1080, "fps": 60}

    async def stop(sid, method):
        assert sid == SID and method == "stop"
        sessions.current.return_value = None

    async def capture(ws, sid, settings):
        await ws.send_bytes(sid.encode())
        await ws.receive()
        if sid == SID:
            cleanup.set()
            await finish.wait()
            finished.set()

    sessions.start, sessions.control = start, stop
    monkeypatch.setattr(server, "bridge", capture)
    app = server.application(7928, "test-key", library=library, sessions=sessions)
    async with (
        TestClient(TestServer(app)) as client,
        asyncio.timeout(5),
        client.ws_connect("/stream/" + SID, headers=ORIGIN) as first,
    ):
        try:
            await first.send_str("test-key")
            assert await first.receive_bytes() == SID.encode()
            await first.send_str("detach")
            await cleanup.wait()
            assert (await client.post("/api/stop", headers=AUTH, json={"sid": SID})).status == 200
            play = {"id": "range", "height": 1080, "fps": 60}
            assert (await client.post("/api/start", headers=AUTH, json=play)).status == 200
            url = "/stream/" + next_sid
            async with client.ws_connect(url, headers=ORIGIN) as second:
                await second.send_str("test-key")
                assert await second.receive_bytes() == next_sid.encode()
                finish.set()
                await finished.wait()
                assert (await client.post("/api/stop", headers=AUTH, json={"sid": SID})).status == 409
                async with client.ws_connect(url, headers=ORIGIN) as extra:
                    await extra.send_str("test-key")
                    assert (await extra.receive()).data == 4009
        finally:
            finish.set()


async def test_session_lifecycle_guards(monkeypatch, tmp_path):
    play = tmp_path / "play"
    monkeypatch.setattr(server, "PLAY", play)
    sessions = server.Sessions()

    async def run(*args):
        if args[0] == "systemd-run":
            play.mkdir()
            write(play / "current.json", {"sid": args[-4], "app": "range", "action": ""})
        return 0

    command = AsyncMock(side_effect=run)
    monkeypatch.setattr(server, "run", command)
    first = await sessions.start("range", 1440, 60)
    args = command.await_args.args
    assert args[-3:] == ("range", "2560x1440", "60")
    assert "--user" in args and "--property=RuntimeDirectoryMode=0700" in args
    with pytest.raises(ValueError, match="End the current"):
        await sessions.start("steam", 1080, 60)
    with pytest.raises(ValueError, match="session has ended"):
        await sessions.control("stale", "stop")
    assert command.await_count == 1
    await sessions.control(first["sid"], "stop")
    command.assert_awaited_with("systemctl", "--user", "stop", "virtax-play.service")


def test_quality_only_accepts_supported_capture_modes():
    assert set(RATES) == {h for w, h in session.gamecast.SCREEN_SIZES}
    for height, modes in RATES.items():
        for fps, tiers in modes.items():
            assert list(tiers) == ["economy", "balanced", "high", "ultra"]
            assert list(tiers.values()) == sorted(set(tiers.values()))
            for quality in tiers:
                selected = options({"fps": str(fps), "quality": quality}, height, 30)
                assert selected == {"codec": "av1", "fps": fps, "quality": quality}
    assert options({"codec": "h264", "fps": "120", "quality": "high"}, 1080, 60) == {
        "codec": "h264",
        "fps": 60,
        "quality": "high",
    }
    for height, requested, default in ((2160, "60", 30), (1440, "90", 60), (1080, "-1", 30)):
        unknown = {"fps": requested, "quality": "200M -vf test", "codec": "raw"}
        assert options(unknown, height, default) == {"codec": "av1", "fps": default, "quality": "balanced"}


@pytest.mark.parametrize(
    "height,codec,fps,quality,rate",
    [
        (1080, "av1", 60, "high", 32),
        (1080, "av1", 120, "high", 48),
        (1440, "av1", 60, "ultra", 68),
        (1440, "h264", 60, "high", 52),
        (2160, "av1", 30, "high", 52),
        (2160, "h264", 30, "economy", 20),
    ],
)
async def test_desktop_uses_viewers_rate_without_changing_game(
    library, tmp_path, monkeypatch, height, codec, fps, quality, rate
):
    monkeypatch.setattr(session, "DATA", tmp_path)
    monkeypatch.setattr(session, "PLAY", tmp_path)
    monkeypatch.setenv("DISPLAY", ":123")
    size = height * 16 // 9, height
    monkeypatch.setattr(session.Desktop, "check", lambda self: size)
    desktop = session.Desktop(SID, library.load()[1]["range"], 0, 30)
    desktop.publish()
    published = json.loads((tmp_path / "current.json").read_text())
    assert published["tunable"] and published["autoMouse"]
    observed = []

    async def record(self, codec, ws, frequency, pending, size, *, bitrate):
        # A desktop can lower and restore its video like a VM.
        assert pending.recovery.target == (frequency, quality if observed == [] else "balanced", None)
        assert pending.switch_ready
        observed.append((frequency, size, codec, bitrate))
        await ws.send_str("ready")

    async def windows(ws, frequency, *, size, capture):
        await capture(ws, frequency, session.gamecast.FrameWindow(), size)

    monkeypatch.setattr(session.desktop_video.DesktopVideo, "send", record)
    monkeypatch.setattr(session.gamecast, "windows", windows)
    app = web.Application()
    app.router.add_get("/stream", desktop.stream)
    async with TestClient(TestServer(app)) as client:
        url = f"/stream?fps={fps}&quality={quality}&codec={codec}"
        async with client.ws_connect(url) as ws:
            assert await ws.receive_str() == "ready"
        async with client.ws_connect("/stream") as ws:
            assert await ws.receive_str() == "ready"
    assert observed == [
        (fps, size, codec, rate),
        (30, size, "av1", RATES[height][30]["balanced"]),
    ]
    assert desktop.fps == 30 and desktop.size == size
    args = session.gamecast.av1(fps, "bgr0", size=size, bitrate=rate)
    for flag, value in {
        "-b:v": f"{rate}M",
        "-fps_mode": "vfr",
        "-bufsize": f"{round(rate * 2000 / fps)}k",
        "-tile-columns": "2",
        "-tile-rows": "2",
        "-bf": "0",
        "-delay": "0",
        "-rc-lookahead": "0",
    }.items():
        assert args[args.index(flag) + 1] == value


async def test_encoder_retries_only_on_startup_and_signals_software_fallback(monkeypatch):
    unavailable = session.gamecast.EncoderUnavailable()
    ws = Mock(closed=False, send_bytes=AsyncMock())
    primary = AsyncMock(side_effect=[unavailable, None, unavailable, unavailable])
    fallback = AsyncMock()
    monkeypatch.setattr(session.gamecast, "video", primary)
    monkeypatch.setattr(session, "h264_video", fallback)
    monkeypatch.setattr(session.asyncio, "sleep", AsyncMock())
    size = (1920, 1080)
    await session.capture(ws, 120, set(), size, codec="av1", quality="high")
    assert primary.await_count == 2
    ws.send_bytes.assert_not_awaited()
    fallback.assert_not_awaited()
    await session.capture(ws, 120, set(), size, codec="av1", quality="high")
    ws.send_bytes.assert_awaited_once_with(b"\x05" + (1080).to_bytes(2, "little"))
    fallback.assert_awaited_once_with(ws, 30, set(), size, bitrate=20, software=True, height=1080)
    primary.side_effect = asyncio.IncompleteReadError(b"", 10)
    with pytest.raises(asyncio.IncompleteReadError):
        await session.capture(ws, 120, set(), size, codec="av1", quality="high")
    assert fallback.await_count == 1


async def test_missing_encoder_header_is_distinct_from_an_interrupted_frame():
    reader = asyncio.StreamReader()
    reader.feed_eof()
    with pytest.raises(session.gamecast.EncoderUnavailable):
        await anext(session.gamecast.ivf_frames(reader))
    reader = asyncio.StreamReader()
    reader.feed_data(b"DKIF" + bytes(28))
    reader.feed_eof()
    with pytest.raises(asyncio.IncompleteReadError):
        await anext(session.gamecast.ivf_frames(reader))


def test_keyboard_labels_follow_xkb_and_modifiers():
    layouts = keyboard.catalog()
    if not layouts:
        pytest.skip("Needs libxkbcommon, XKB data and setxkbmap")
    for item in layouts.values():
        assert len(item["levels"]) in (2, 4)
        for level in item["levels"]:
            assert list(map(len, level)) == [13, 13, 11, 11]
    fr = layouts["fr"]["levels"]
    assert fr[0][1].startswith("azerty") and fr[0][0][2] == "é"
    assert fr[1][0][2] == "2" and fr[2][0][10] == "@"
    assert layouts["de"]["levels"][0][1].startswith("qwertz")
    assert layouts["us:dvorak"]["levels"][0][1].startswith("',.py")
    assert layouts["us:colemak"]["levels"][0][1].startswith("qwfpg")


async def test_keyboard_requires_current_session_and_private_display(monkeypatch, tmp_path):
    target = keyboard.Keyboard(tmp_path, SID)
    start = AsyncMock()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    lock = tmp_path / ".X94-lock"
    lock.write_text("123")
    monkeypatch.setattr(keyboard, "DISPLAY_LOCK", lock)
    screen = Mock(return_value=(":94", str(tmp_path / "auth"), None))
    monkeypatch.setattr(keyboard.gamecast, "xvfb_target", screen)
    await target.apply("fr")
    write(tmp_path / "current.json", {"sid": "another"})
    await target.apply("fr")
    screen.assert_not_called()
    write(tmp_path / "current.json", {"sid": SID})
    assert target.target() == {"DISPLAY": ":94", "XAUTHORITY": str(tmp_path / "auth")}
    for display, auth in ((":0", str(tmp_path / "auth")), (":94", "/wrong/auth")):
        screen.return_value = display, auth, None
        await target.apply("de")
    start.assert_not_called()
    assert target.layout is None


async def test_keyboard_uses_only_host_layouts_and_keeps_last_success(monkeypatch, tmp_path):
    target = keyboard.Keyboard(tmp_path, SID)
    env = {"DISPLAY": ":123", "XAUTHORITY": str(tmp_path / "auth")}
    monkeypatch.setattr(target, "target", lambda: env)
    child = Mock(returncode=0, wait=AsyncMock(return_value=0))
    start = AsyncMock(return_value=child)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    for invalid in ("--help", "fr,us", "us:unknown", "../../foo", "us; touch bad"):
        await target.apply(invalid)
    start.assert_not_called()
    await target.apply("us:dvorak")
    await target.apply("us:dvorak")
    start.assert_awaited_once()
    assert start.await_args.kwargs["env"] == env
    assert start.await_args.args[-6:] == ("-layout", "us", "-variant", "dvorak", "-option", "")
    child.wait.return_value = 1
    await target.apply("fr")
    assert target.layout == "us:dvorak"


async def test_bridge_relays_only_frames_and_controls(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "PLAY", tmp_path)
    got = asyncio.Event()
    changes = []

    async def change(self, key):
        changes.append(key)
        if key != "de":
            self.layout = key

    monkeypatch.setattr(keyboard.Keyboard, "apply", change)

    async def stream(request):
        assert dict(request.query) == {"fps": "120", "codec": "av1", "quality": "high"}
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_bytes(b"\1frame")
        assert await ws.receive_json() == ["ack", 1]
        assert await ws.receive_json() == ["release"]
        assert await ws.receive_json() == ["key", "KeyQ", True]
        assert await ws.receive_json() == ["release"]
        assert await ws.receive_json() == ["key", "KeyQ", False]
        got.set()
        return ws

    site = web.Application()
    site.router.add_get("/stream", stream)
    runner = web.AppRunner(site)
    await runner.setup()
    await web.UnixSite(runner, str(tmp_path / f"{SID}.sock")).start()

    async def gateway(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await server.bridge(ws, SID, {"fps": 120, "codec": "av1", "quality": "high"})
        return ws

    outer = web.Application()
    outer.router.add_get("/", gateway)
    try:
        async with TestClient(TestServer(outer)) as client, client.ws_connect("/") as ws:
            assert await ws.receive_bytes() == b"\1frame"
            await ws.send_json(["ack", 1])
            await ws.send_json(["layout", "not-allowed"])
            await ws.send_json(["layout", "fr"])
            await ws.send_json(["layout", "fr"])
            await ws.send_json(["key", "KeyQ", True])
            await ws.send_json(["layout", "de"])
            failure = await ws.receive_bytes(timeout=2)
            assert failure[0] == 4 and json.loads(failure[1:]) == ["de", "fr"]
            await ws.send_json(["key", "KeyQ", False])
            async with asyncio.timeout(2):
                await got.wait()
            assert changes == ["us", "fr", "de"]
    finally:
        await runner.cleanup()


AVI_HEADER = b"RIFF\xff\xff\xff\xffAVI JUNK\x03\0\0\0abc\0LIST\xff\xff\xff\xffmovi"


async def test_avc_does_not_wait_for_another_frame_or_eof():
    from tools.launcher.avc import access_units

    reader = asyncio.StreamReader()
    reader.feed_data(AVI_HEADER)
    units = access_units(reader)
    async with asyncio.timeout(2):
        for frame in (b"\x00\x00\x00\x01\x67" + b"f" * 65532, b"\x00\x00\x01\x65", b"x" * 120000):
            reader.feed_data(b"00dc\0\0\0\0")  # A timestamp gap is not a frame.
            reader.feed_data(b"00dc" + len(frame).to_bytes(4, "little") + frame[:2])
            pending = asyncio.create_task(anext(units))
            await asyncio.sleep(0)
            assert not pending.done()
            reader.feed_data(frame[2:])
            assert await pending == frame
            if len(frame) % 2:
                reader.feed_data(b"\0")
    await units.aclose()


@pytest.mark.parametrize(
    "payload",
    [
        b"bad data....",
        AVI_HEADER[:-4] + b"junk",
        AVI_HEADER[:12] + b"JUNK\xff\xff\xff\xff",
        AVI_HEADER + b"00dc\xff\xff\xff\xff",
        AVI_HEADER + b"01wb\0\0\0\0",
    ],
)
async def test_avc_rejects_unexpected_or_oversized_chunks(payload):
    from tools.launcher.avc import access_units

    reader = asyncio.StreamReader()
    reader.feed_data(payload)
    reader.feed_eof()
    with pytest.raises(ValueError, match=r"AVI|H\.264"):
        await anext(access_units(reader))


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="Private desktop socket")
@pytest.mark.parametrize("height,base,fast", [(1440, 60, 120), (2160, 30, 60)])
async def test_fast_desktop_requires_a_current_capability_and_matching_authenticated_viewer(
    library, tmp_path, monkeypatch, height, base, fast
):
    # Exercise the real viewer handshake, published session and private
    # socket, without launching X, configuring input or starting an encoder.
    size = height * 16 // 9, height
    monkeypatch.setattr(session, "DATA", tmp_path)
    monkeypatch.setattr(session.Desktop, "check", lambda self: size)
    monkeypatch.setattr(server.Keyboard, "apply", AsyncMock())
    calls = []

    async def capture(ws, desktop, **settings):
        assert desktop == size
        calls.append(settings)
        await ws.send_bytes(b"frame")

    monkeypatch.setattr(session.desktop_video, "stream", capture)
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        monkeypatch.setattr(session, "PLAY", folder)
        monkeypatch.setattr(server, "PLAY", folder)
        desktop = session.Desktop(SID, library.load()[1]["minecraft"], 0, base)
        desktop.publish()
        private = web.Application()
        private.router.add_get("/stream", desktop.stream)
        runner = web.AppRunner(private, access_log=None)
        await runner.setup()
        try:
            await web.UnixSite(runner, desktop.socket).start()
            sessions = server.Sessions()
            app = server.application(7928, "test-key", library=library, sessions=sessions)
            async with TestClient(TestServer(app)) as client:
                catalog = await (await client.get("/api/library", headers=AUTH)).json()
                assert str(fast) not in catalog["rates"][str(height)]
                assert str(fast) in catalog["fastDesktop"][str(height)]
                assert catalog["session"]["fastDesktop"] is True
                url = f"/stream/{SID}?codec=av1-10&fps={fast}&quality=high"
                async with client.ws_connect(url + "&fast=1", headers=ORIGIN) as ws:
                    await ws.send_str("wrong")
                    assert (await ws.receive()).data == 1008
                assert not calls
                for supported, query, expected in (
                    (False, "&fast=1", base),
                    (True, "", base),
                    (True, "&fast=1", fast),
                ):
                    desktop.publish()
                    if not supported:
                        previous = sessions.current()
                        previous.pop("fastDesktop")
                        write(folder / "current.json", previous)
                    async with client.ws_connect(url + query, headers=ORIGIN) as ws:
                        await ws.send_str("test-key")
                        assert await ws.receive_bytes() == b"frame"
                        assert (await ws.receive()).data == 1000
                    settings = {"codec": "av1-10", "fps": expected, "quality": "high"}
                    if expected == fast:
                        settings["fast"] = "1"
                    assert calls[-1] == settings
                assert desktop.fps == base and desktop.size == size and desktop.viewer is None
        finally:
            await runner.cleanup()
