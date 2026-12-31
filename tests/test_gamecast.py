import ctypes as ct
import os
from unittest.mock import AsyncMock, MagicMock, Mock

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
    controls.root = object()
    controls.held = set()
    controls.event(["point", -1, 0])
    controls.event(["point", 1920, 1080])
    controls.event(["point", 1919, 1079])
    controls.x.XWarpPointer.assert_called_once_with(
        controls.display, 0, controls.root, 0, 0, 0, 0, 1919, 1079
    )
    controls.test.XTestFakeMotionEvent.assert_not_called()
    controls.test.XTestFakeRelativeMotionEvent.assert_not_called()
    controls.event(["move", -4, 3])
    controls.test.XTestFakeRelativeMotionEvent.assert_called_once_with(controls.display, -4, 3, 0)
    controls.event(["wheel", -1])
    controls.test.XTestFakeButtonEvent.assert_called_with(controls.display, 4, False, 0)
    assert not controls.held


def test_automatic_mouse_switches_between_menu_and_camera():
    controls = gamecast.Controls.__new__(gamecast.Controls)
    controls.display, controls.root = object(), object()
    controls.x, controls.test, controls.fixes = Mock(), Mock(), Mock()
    controls.cursor_serial = None
    pixels = (ct.c_ulong * 2)(0, 0xFF000000)
    image = gamecast.CursorImage(width=2, height=1, pixels=pixels, serial=1)
    controls.fixes.XFixesGetCursorImage.return_value = ct.pointer(image)
    controls.event(["point", 1475, 812, 1, 0])
    controls.x.XWarpPointer.assert_called_once_with(
        controls.display, 0, controls.root, 0, 0, 0, 0, 1475, 812
    )
    controls.test.XTestFakeRelativeMotionEvent.assert_not_called()

    # A game hides the cursor and may warp it back to center after every frame.
    image.serial = 2
    pixels[1] = 0
    controls.event(["point", 1400, 830, 0, 0])  # Released lock, re-entry or click.
    controls.event(["point", 1476, 812, 1, -2])
    controls.test.XTestFakeRelativeMotionEvent.assert_called_once_with(controls.display, 1, -2, 0)
    assert controls.x.XWarpPointer.call_count == 1
    assert controls.x.XFree.call_count == 3

    # Explicit menu mode bypasses detection for software cursors. A missing
    # XFixes image also falls back to a menu warp, never absolute XTest motion.
    controls.event(["point", 77, 53])
    controls.x.XWarpPointer.assert_called_with(controls.display, 0, controls.root, 0, 0, 0, 0, 77, 53)
    controls.fixes.XFixesGetCursorImage.return_value = None
    controls.event(["point", 81, 55, 4, 2])
    controls.x.XWarpPointer.assert_called_with(controls.display, 0, controls.root, 0, 0, 0, 0, 81, 55)
    assert controls.x.XFree.call_count == 3
    controls.test.XTestFakeMotionEvent.assert_not_called()


async def test_launcher_hears_when_the_game_takes_or_frees_the_mouse(monkeypatch):
    monkeypatch.setattr(gamecast.asyncio, "sleep", AsyncMock())
    states = [False, False, True, False, False, True, True, True]
    controls, ws = Mock(), AsyncMock()
    controls.cursor_hidden.side_effect = [*states, ConnectionError]
    with pytest.raises(ConnectionError):
        await gamecast.cursor(ws, controls)
    # A single hidden sample between two visible cursors is not a mode change.
    assert [call.args[0] for call in ws.send_bytes.await_args_list] == [b"\x0e\x00", b"\x0e\x01"]


def test_invalid_automatic_mouse_events_are_ignored():
    controls = gamecast.Controls.__new__(gamecast.Controls)
    controls.motion, controls.cursor_hidden, controls.flush = Mock(), Mock(), Mock()
    for point in (
        [1920, 50, 1, 1],
        [0, -1, 2, 2],
        [1, 2, 3],
        [1, 2, 3, 4, 5],
        [1, 2, -257, 3],
        [1, 2, 3, 2.5],
        [1, 2, True, 4],
        [1, 2, "4", 3],
    ):
        controls.event(["point", *point])
    controls.cursor_hidden.assert_not_called()
    controls.motion.assert_not_called()
    controls.flush.assert_not_called()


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
    qhd = [*args[:4], "2560x1440x24", "-auth", str(cookie), "-nolisten", "tcp", "-noreset"]
    assert gamecast.private_screen(123, qhd, tmp_path) == (":71", str(cookie), (2560, 1440))
    with pytest.raises(ValueError, match="dedicated"):
        gamecast.private_screen(123, [*args[:4], "2560x1440x16", *args[5:]], tmp_path)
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
    controls.return_value.size = (1600, 900)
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


@pytest.mark.parametrize("width,height", gamecast.SCREEN_SIZES)
def test_attached_input_bounds(width, height):
    controls = gamecast.Controls.__new__(gamecast.Controls)
    controls.x = Mock()
    controls.test = Mock()
    controls.display = object()
    controls.root = object()
    controls.size = (width, height)
    controls.event(["point", width - 1, height - 1])
    controls.event(["point", width, height - 1])
    controls.event(["point", width - 1, height])
    controls.x.XWarpPointer.assert_called_once_with(
        controls.display, 0, controls.root, 0, 0, 0, 0, width - 1, height - 1
    )


async def test_windows_uses_native_qhd_with_audio(monkeypatch):
    controls = Mock(size=(2560, 1440))
    monkeypatch.setattr(gamecast, "Controls", lambda: controls)
    audio, video = AsyncMock(), AsyncMock()
    monkeypatch.setattr(gamecast, "audio", audio)
    monkeypatch.setattr(gamecast, "video", video)
    ws = MagicMock()
    await gamecast.windows(ws, 60)
    video.assert_awaited_once_with(ws, 60, set(), (2560, 1440))
    audio.assert_awaited_once_with(ws)
    controls.close.assert_called_once()


@pytest.mark.parametrize("observed,expected", [((1280, 720), None), ((1920, 1080), (2560, 1440))])
async def test_windows_refuses_unknown_or_changed_dimensions(monkeypatch, observed, expected):
    controls = Mock(size=observed)
    monkeypatch.setattr(gamecast, "Controls", lambda: controls)
    audio, video = AsyncMock(), AsyncMock()
    monkeypatch.setattr(gamecast, "audio", audio)
    monkeypatch.setattr(gamecast, "video", video)
    ws = AsyncMock()
    await gamecast.windows(ws, 60, size=expected)
    ws.close.assert_awaited_once_with(code=1011, message=b"Unexpected display size")
    controls.close.assert_called_once()
    audio.assert_not_called()
    video.assert_not_called()


@pytest.mark.parametrize("size,rate", [((1600, 900), "18M"), ((1920, 1080), "18M"), ((2560, 1440), "32M")])
async def test_host_capture_has_native_size_and_color_metadata(monkeypatch, size, rate):
    process = MagicMock()
    monkeypatch.setenv("DISPLAY", ":94")
    monkeypatch.setattr(gamecast, "process", process)
    monkeypatch.setattr(gamecast, "send_ivf", AsyncMock())
    await gamecast.video(Mock(), 60, set(), size)
    args = process.call_args.args
    assert args[args.index("-video_size") + 1] == f"{size[0]}x{size[1]}"
    assert args[args.index("-colorspace") + 1] == "smpte170m"
    assert args[args.index("-color_range") + 1] == "tv"
    assert args[args.index("-b:v") + 1] == rate
    if size == (2560, 1440):
        assert args[args.index("-tile-rows") + 1] == args[args.index("-tile-columns") + 1] == "2"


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
