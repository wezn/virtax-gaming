from unittest.mock import Mock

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
