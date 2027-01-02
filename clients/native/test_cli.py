"""Use an isolated launcher and SDL dummy drivers. No personal display, keyboard or game."""

import asyncio
import os
import struct
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from tools.launcher import library_fixture, server

from .access import CLOSED
from .fixtures import video
from .protocol import Mode


@pytest.mark.skipif(sys.platform == "win32", reason="The library's server needs Linux")
@pytest.mark.parametrize("codec", ["av1", "h264"])
async def test_pipe_to_real_entry_point_reconnect_and_move(codec):
    mode = Mode(codec, 720, 60, "balanced")
    packet = (await video(mode, 1, flight=True))[0]
    streams = []
    arguments = []
    acknowledgements = []

    async with library_fixture.studio("normal", b"") as (fixture, link):

        async def bridge(ws, sid, settings, *, vm_socket):
            assert vm_socket == "slipstream" and settings["codec"] == codec
            vm = fixture.machines[vm_socket]
            vm.set_phase("playing")
            streams.append(sid)
            try:
                await ws.send_bytes(packet)
                while True:
                    msg = await ws.receive_json(timeout=3)
                    if msg[0] == "ack":
                        if (listing := Path("/proc", str(process.pid), "cmdline")).exists():
                            arguments.append(await asyncio.to_thread(listing.read_bytes))
                        acknowledgements.append(msg[1])
                        break
                # An unplanned interruption permits reconnect. Explicit move
                # ends the second stream and must never be retried.
                await ws.close(code=1013 if len(streams) == 1 else 4010)
            finally:
                vm.set_phase("paused")

        with patch.object(server, "bridge", bridge):
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "clients.native",
                "--game",
                "slipstream",
                "--link-stdin",
                "--decoder",
                "cpu",
                "--codec",
                codec,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={
                    **os.environ,
                    "SDL_VIDEODRIVER": "dummy",
                    "SDL_RENDER_DRIVER": "software",
                    "SDL_AUDIODRIVER": "dummy",
                },
            )
            try:
                async with asyncio.timeout(12):
                    out, err = await process.communicate((link + "\n").encode())
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
        absent = link.split("#")[1].encode() not in b"".join(arguments) + out + err
        assert absent
        assert process.returncode == 1, err
        assert out.count(b"Reconnecting") == 1 and CLOSED[4010].encode() in err, err
        same_vm = len(streams) == 2 and streams[0] == streams[1]
        assert same_vm
        assert acknowledgements == [struct.unpack_from("<I", packet, 1)[0]] * 2


@pytest.mark.parametrize("approved", [False, True])
async def test_fullscreen_never_covers_transfer_consent(monkeypatch, approved):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from . import __main__ as cli
    from .access import Refused

    states = []
    game = SimpleNamespace(mode=Mode("av1", 720, 60, "balanced"))
    command = object()

    def verify():
        states.append("confirm")
        return approved

    async def prepare(selected, *, confirm):
        assert selected is game
        if not confirm():
            raise Refused("Declined")
        return command

    def open_player(mode, *, hidden, **kwargs):
        assert hidden and mode == game.mode
        states.append("validate")
        lib = SimpleNamespace(
            vx_show=lambda _: states.append("show"),
            vx_controllers=lambda _: None,
            vx_fullscreen=lambda _: states.append("fullscreen"),
        )
        return nullcontext(SimpleNamespace(lib=lib, handle=None))

    api = SimpleNamespace(games=AsyncMock(return_value={"slipstream": game}), prepare=prepare)
    play = AsyncMock()
    monkeypatch.setattr(cli, "Gateway", lambda _: nullcontext(api))
    monkeypatch.setattr(cli, "private_line", lambda *_, **kwargs: "unused")
    monkeypatch.setattr(cli.Access, "bookmark", lambda _: None)
    monkeypatch.setattr(cli, "Player", open_player)
    monkeypatch.setattr(cli, "confirm", verify)
    monkeypatch.setattr(cli, "play", play)
    args = SimpleNamespace(
        account=False,
        link_stdin=True,
        game="slipstream",
        codec="av1",
        fps=60,
        quality="balanced",
        decoder="cpu",
        fullscreen=True,
        vsync=False,
        mute=False,
    )
    if approved:
        await cli.run(args)
        assert states == ["validate", "confirm", "show", "fullscreen"]
        assert play.await_args.kwargs["command"] is command
    else:
        with pytest.raises(Refused, match="Declined"):
            await cli.run(args)
        assert states == ["validate", "confirm"]
        play.assert_not_awaited()
