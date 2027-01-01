import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest

from tools.launcher import accounts_fixture as fx

from .access import Disconnected, Game, Gateway, Refused
from .demo import card, run
from .fixtures import authorized, video
from .media import Player
from .playback import Playback, play
from .protocol import Mode, ProtocolError


@pytest.mark.parametrize("codec", ["av1", "h264"])
async def test_verified_sign_in_to_display_and_input_response(codec):
    assert (await run(codec))["verified_pictures"] == 3


async def test_transient_disconnect_resumes_only_the_same_game(monkeypatch):
    mode = Mode("av1", 720, 60, "balanced")
    frames = [packet[5:] for packet in await video(mode, 2, card=True)]
    sessions = []

    async def interrupt(self, ws):
        sessions.append(self.game.key)
        assert await fx.frame(ws)
        if len(sessions) == 1:
            raise Disconnected(1013)

    monkeypatch.setattr(Playback, "run", interrupt)
    with patch.object(fx.Machine, "stream", card):
        async with fx.stack(frame=frames) as stack:
            access = await authorized(stack, "alice", games=("slipstream",))
            async with Gateway(access, ca=stack.ca) as api:
                game = (await api.games("av1", 60, "balanced"))["slipstream"]
                with Player(mode, headless=True) as player:
                    await play(api, game, player)
                assert sessions == ["slipstream", "slipstream"]
                assert len(stack.rooms) == 1
                room, _ = next(iter(stack.rooms.values()))
                assert room.machine.streams == 2


@pytest.mark.parametrize("code", [1008, 4004, 4009, 4010, 4401])
async def test_no_reconnect_after_denial_or_transfer(code):
    api = AsyncMock()
    api.prepare.return_value = {"sid": "unused"}

    @asynccontextmanager
    async def refuse(*_):
        raise Disconnected(code)
        yield

    api.attach = refuse
    with pytest.raises(Refused):
        await play(api, Game("range", Mode("av1", 1080, 60, "balanced"), {}), None)
    api.resume.assert_not_called()


async def test_ack_after_draw_and_ordered_mode_change(monkeypatch):
    monkeypatch.setenv("SDL_AUDIODRIVER", "dummy")
    mode = Mode("av1", 720, 60, "balanced")
    small = Mode("h264", 360, 30, "balanced")
    frames = [
        b"\x0c",
        (await video(mode, 1))[0],
        b"\x02\0" + bytes(1920),
        b"\x05\x68\x01",
        b"\x09\xff",
        (await video(small, 1))[0],
        b"bad",
    ]

    async def receive():
        return SimpleNamespace(type=aiohttp.WSMsgType.BINARY, data=frames.pop(0))

    messages = []
    with Player(mode, headless=True, audio=True) as player:
        playback = Playback(player, Game("range", mode, {}))

        async def send(value):
            messages.append((json.loads(value), playback.frames))

        ws = SimpleNamespace(receive=receive, send_str=send, closed=False)
        with pytest.raises(ProtocolError):
            await playback.run(ws, interactive=False)
        assert messages[0] == (["audio", "pcm"], 0)
        assert messages[1][0][:2] == ["ack", 1] and len(messages[1][0]) == 3
        assert messages[1][1] == 1
        assert messages[2:] == [
            (["audio", "opus"], 1),
            (["audio", "pcm"], 1),
            (["ack", 1], 2),
            (["release"], 2),
        ]
        assert player.audio_ms == 0
        assert playback.changes == 1


@pytest.mark.parametrize("automatic", [True, False])
async def test_imported_guest_mouse_mode_selection_and_escape(automatic, monkeypatch):
    from .access import Session

    mode = Mode("av1", 1080, 60, "balanced")
    game = Game("imported", mode, {})
    changes = []

    @asynccontextmanager
    async def attach(_game, command):
        yield None, Session("session", "viewer", auto_mouse=automatic)

    async def check(self, _ws):
        controls = self.controls
        assert controls.automatic is automatic
        self.cursor_hidden = False
        assert await self.key(67, True) == [["release"]]  # F10
        assert self.follow is automatic
        assert controls.locked is not automatic
        if automatic:
            # Toggling follow while the cursor is visible must not grab it.
            assert await self.key(67, True) == [["release"]]
            assert not self.follow and not controls.locked
            self.cursor_hidden = True
            assert await self.key(67, True) == [["release"]]
        assert controls.locked
        assert controls.move(-1, -1, 512, 30, 800, 600) == [["move", 512, 30]]
        assert await self.key(41, True) == [["release"]]  # Escape
        assert not self.follow and not controls.locked
        assert controls.move(400, 300, 8, -2, 800, 600) == [
            ["point", 960, 540, 0, 0] if automatic else ["point", 960, 540]
        ]

    player = SimpleNamespace(lib=SimpleNamespace(vx_relative=lambda enabled: changes.append(enabled) or 0))
    monkeypatch.setattr(Playback, "run", check)
    await play(SimpleNamespace(attach=attach), game, player, command={})
    assert changes == ([False, False, True, False] if automatic else [True, False])


async def test_window_boundary_resets_travel_and_focus_loss_releases_all():
    values = iter(
        [
            (3, [0, 1, 400, 300, 800, 600]),
            (2, [401, 299, 1, -1, 800, 600]),
            (8, []),  # Enter, leave or resize.
            (2, [400, 300, -1, 1, 800, 600]),
            (5, [0]),
            (2, [401, 299, 1, -1, 800, 600]),
            (5, [1]),
            (2, [401, 299, 1, -1, 800, 600]),
            (0, []),
            (6, []),
        ]
    )

    def poll(_, output):
        kind, args = next(values)
        output[: len(args)] = args
        return kind

    lib = SimpleNamespace(
        vx_poll=poll, vx_focused=lambda _: 1, vx_relative=lambda _: 0, vx_pad=lambda *_: 0
    )
    game = Game("imported", Mode("av1", 1080, 60, "balanced"), {})
    playback = Playback(SimpleNamespace(lib=lib, handle=0), game)
    playback.controls.automatic = True
    playback.ready.set()
    playback.send = AsyncMock()
    await playback.inputs()
    assert [call.args[0] for call in playback.send.await_args_list] == [
        ["point", 960, 540, 0, 0],
        ["button", 0, True],
        ["point", 962, 537, 1, -1],
        ["point", 960, 540, 0, 0],
        ["release"],
        ["point", 962, 537, 0, 0],
    ]
