import os
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp.test_utils import TestClient, TestServer

from tools import gamecast


def test_release_controls():
    controls = gamecast.Controls.__new__(gamecast.Controls)
    controls.x = Mock()
    controls.test = Mock()
    controls.display = object()
    controls.held = set()
    controls.keys = {"KeyW": 25}
    controls.event(["key", "KeyW", True])
    controls.event(["key", "KeyW", True])
    controls.event(["key", "Escape", True])
    controls.event(["button", 0, True])
    controls.event(["move", 9000, 0])
    controls.test.XTestFakeRelativeMotionEvent.assert_not_called()
    controls.test.XTestFakeKeyEvent.assert_called_once_with(controls.display, 25, True, 0)
    controls.close()
    controls.test.XTestFakeKeyEvent.assert_called_with(controls.display, 25, False, 0)
    controls.test.XTestFakeButtonEvent.assert_called_with(controls.display, 1, False, 0)
    assert not controls.held


async def test_reject_before_opening_display(monkeypatch):
    controls = Mock()
    monkeypatch.setattr(gamecast, "Controls", controls)
    async with TestClient(TestServer(gamecast.app(7920, "secret", 60))) as client:
        assert (await client.get("/", headers={"Host": "evil.test"})).status == 403
        headers = {"Host": "localhost:7920", "Origin": "https://evil.test"}
        assert (await client.get("/stream", headers=headers)).status == 403
        headers["Origin"] = "http://localhost:7920"
        async with client.ws_connect("/stream", headers=headers) as ws:
            await ws.send_str("wrong")
            assert (await ws.receive()).data == 1008
    controls.assert_not_called()


def test_menu_bounds_and_scroll():
    controls = gamecast.Controls.__new__(gamecast.Controls)
    controls.x = Mock()
    controls.test = Mock()
    controls.display = object()
    controls.held = set()
    controls.event(["point", -1, 0])
    controls.event(["point", 1920, 1080])
    controls.event(["point", 1919, 1079])
    controls.test.XTestFakeMotionEvent.assert_called_once_with(controls.display, 0, 1919, 1079, 0)
    controls.event(["wheel", -1])
    controls.test.XTestFakeButtonEvent.assert_called_with(controls.display, 4, False, 0)
    assert not controls.held


def test_private_screen_rejects_unsafe_or_reused_displays(tmp_path):
    cookie = tmp_path / "auth"
    cookie.write_bytes(b"test")
    cookie.chmod(0o600)
    (tmp_path / ".X71-lock").write_text("  123\n")
    args = [
        "Xvfb",
        ":71",
        "-screen",
        "0",
        "1600x900x24",
        "-nolisten",
        "tcp",
        "-auth",
        str(cookie),
        "-noreset",
    ]
    assert gamecast.private_screen(123, args, tmp_path) == (":71", str(cookie), (1600, 900))
    with pytest.raises(ValueError, match="changed"):
        gamecast.private_screen(124, args, tmp_path)
    with pytest.raises(ValueError, match="private Xvfb"):
        gamecast.private_screen(123, [*args, "-ac"], tmp_path)
    with pytest.raises(ValueError, match="dedicated"):
        gamecast.private_screen(123, ["Xvfb", ":0", *args[2:]], tmp_path)
    cookie.chmod(0o644)
    with pytest.raises(ValueError, match="Xauthority"):
        gamecast.private_screen(123, args, tmp_path)


@pytest.mark.skipif(not hasattr(os, "pidfd_open"), reason="Linux process lifetime check")
async def test_attach_opens_only_after_auth_and_uses_native_size(monkeypatch):
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setenv("XAUTHORITY", "/unused")
    monkeypatch.setattr(gamecast, "xvfb_target", lambda pid: (":71", "/test-auth", (1600, 900)))
    controls = Mock()
    controls.return_value.held = set()
    audio = AsyncMock()
    video = AsyncMock()
    monkeypatch.setattr(gamecast, "Controls", controls)
    monkeypatch.setattr(gamecast, "audio", audio)
    monkeypatch.setattr(gamecast, "video", video)
    server = gamecast.attached_app(7920, "secret", 60, os.getpid())
    headers = {"Host": "localhost:7920", "Origin": "http://localhost:7920"}
    async with TestClient(TestServer(server)) as client:
        assert (await client.get("/", headers=headers)).status == 200
        async with client.ws_connect("/stream", headers=headers) as ws:
            await ws.send_str("wrong")
            assert (await ws.receive()).data == 1008
        controls.assert_not_called()
        video.assert_not_called()
        async with client.ws_connect("/stream", headers=headers) as ws:
            await ws.send_str("secret")
            assert await ws.receive_str() == "desktop"
            await ws.receive()
    assert os.environ["DISPLAY"] == ":71"
    assert os.environ["XAUTHORITY"] == "/test-auth"
    assert controls.return_value.size == (1600, 900)
    controls.return_value.close.assert_called_once()
    video.assert_awaited_once()
    assert video.await_args.args[3] == (1600, 900)
    audio.assert_not_called()


def test_attached_input_bounds():
    controls = gamecast.Controls.__new__(gamecast.Controls)
    controls.x = Mock()
    controls.test = Mock()
    controls.display = object()
    controls.size = (1600, 900)
    controls.event(["point", 1599, 899])
    controls.event(["point", 1600, 899])
    controls.event(["point", 1599, 900])
    controls.test.XTestFakeMotionEvent.assert_called_once_with(controls.display, 0, 1599, 899, 0)


async def test_one_authenticated_player_and_reconnect():
    async def play(ws):
        await ws.receive()
        await ws.close()

    server = gamecast.application(7920, "secret", "flight", play)
    headers = {"Host": "localhost:7920", "Origin": "http://localhost:7920"}
    async with TestClient(TestServer(server)) as client:
        async with client.ws_connect("/stream", headers=headers) as first:
            await first.send_str("secret")
            assert await first.receive_str() == "flight"
            async with client.ws_connect("/stream", headers=headers) as second:
                await second.send_str("secret")
                assert (await second.receive()).data == 1013
            await first.send_str("finish")
            await first.receive()
        async with client.ws_connect("/stream", headers=headers) as third:
            await third.send_str("secret")
            assert await third.receive_str() == "flight"
