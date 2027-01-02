"""CPU-only checks. Including an SDL window without a display, GPU or sound device."""

import re
import sys
from pathlib import Path

import pytest

from tools.launcher.audio import Opus

from .fixtures import video
from .media import DecodeError, MediaError, Player, library
from .protocol import Mode, Sound, Stream


@pytest.mark.parametrize("codec", ["av1", "h264"])
@pytest.mark.parametrize("flight", [True, False])
async def test_decoded_frames_reach_the_surface(codec, flight):
    mode = Mode(codec, 720, 60, "balanced")
    stream = Stream(mode, flight=flight)
    packets = await video(mode, 4, flight=flight)
    with Player(mode, headless=True) as player:
        assert player.renderer == "surface"
        for i, data in enumerate(packets):
            picture = stream.parse(data, 0)
            timing = player.decode(picture)
            player.draw(timing)
            player.present(timing)
            assert timing.packet_bytes == len(data) - picture.offset
            assert timing.downloaded_bytes == timing.uploaded_bytes == 0
            assert timing.converted_bytes == 1280 * 720 * 4
            assert (timing.lamp > 190) == bool(i % 2)
            rgb = player.rgb(426, 50)
            assert min(rgb) > 215 if i % 2 else max(rgb) < 30


@pytest.mark.parametrize("game_colors,matrix", [(False, 1), (True, 6)])
async def test_av1_matrix_comes_from_the_keyframe(game_colors, matrix):
    # Older FFmpeg hardware decoders report the primaries here instead.
    mode = Mode("av1", 720, 60, "balanced")
    picture = Stream(mode).parse((await video(mode, 1, game_colors=game_colors))[0], 0)
    with Player(mode, headless=True) as player:

        def read(data, offset):
            return player.lib.vx_av1_matrix(player.handle, data, len(data), offset)

        assert read(picture.data, picture.offset) == matrix
        assert read(b"garbage", 0) == read(b"", 0) == -1
        # The reader must leave the real decoder alone.
        player.draw(player.decode(picture))


async def test_mode_change_resets_references_and_bounds_video():
    mode = Mode("av1", 720, 60, "balanced")
    stream = Stream(mode)
    with Player(mode, headless=True) as player:
        old = stream.parse((await video(mode, 1))[0], 0)
        player.draw(player.decode(old))
        fallback = stream.parse(b"\x05\x68\x01", 1)
        player.configure(fallback)
        new = stream.parse((await video(fallback, 1))[0], 2)
        player.draw(player.decode(new))
        with pytest.raises(MediaError):
            player.rgb(640, 0)
        player.configure(Mode("h264", 720, 30, "balanced"))
        with pytest.raises(DecodeError):
            player.decode(old)
        player.configure(mode)
        with pytest.raises(DecodeError):
            player.decode(Stream(mode).parse(b"\x01\x01\x00\x00\x00garbage", 0))


async def test_stream_can_open_smaller_but_never_change_size():
    mode = Mode("h264-52", 1080, 120, "balanced")
    small = [Stream(mode).parse(p, 0) for p in await video(Mode("h264-52", 720, 120, "balanced"), 1)]
    large = [Stream(mode).parse(p, 0) for p in await video(mode, 1)]
    with Player(mode, headless=True) as player:
        player.draw(player.decode(small[0]))
        assert player.height == 720
        with pytest.raises(MediaError):
            player.rgb(1280, 0)
        with pytest.raises(DecodeError):
            player.decode(large[0])
        player.configure(mode)
        player.draw(player.decode(large[0]))
        assert player.height == 1080
        player.configure(Mode("h264", 720, 30, "balanced"))
        with pytest.raises(DecodeError):
            player.decode(large[0])


async def test_window_audio_and_muting(monkeypatch):
    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    monkeypatch.setenv("SDL_AUDIODRIVER", "dummy")
    mode = Mode("h264-52", 720, 60, "balanced")
    stream = Stream(mode)
    with Player(mode, audio=True) as player:
        assert player.renderer == "software"
        for frame in await video(mode, 2, card=True):
            times = player.decode(stream.parse(frame, 0))
            player.draw(times)
            player.present(times)
            assert times.uploaded_bytes == 1280 * 720 * 3 // 2
        assert player.audio_ms == 0
        assert player.audio(Sound(bytes(1920), False))
        if sys.platform == "linux":  # The server's encoder. Elsewhere the app's check covers decoding.
            assert player.audio(stream.parse(Opus().compress(bytes(1920)), 0))
        assert not all(player.audio(Sound(bytes(1920), False)) for _ in range(50))
        assert 0 <= player.audio_ms <= 80
        player.silence()
        assert player.audio_ms == 0
        with pytest.raises(MediaError):
            player.audio(Sound(b"\xff", True))
        with pytest.raises(MediaError):
            player.audio(Sound(bytes(99), False))


def test_every_call_has_its_types():
    # Without them Python cuts a 64-bit address short, which only fails on some systems.
    folder = Path(__file__).parent
    calls = {
        n for f in folder.glob("*.c") for n in re.findall(r"^API [^(\n]*?(vx_\w+)\(", f.read_text(), re.M)
    }
    lib = library()
    assert len(calls) > 40
    assert all(name in vars(lib) and vars(lib)[name].argtypes is not None for name in calls)


def test_new_window_fits_the_screen(monkeypatch):
    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")  # Its screen is 1024 by 768.
    with Player(Mode("h264", 720, 60, "balanced")) as player:
        player.lib.vx_fit(player.handle)
        assert player.size[:2] == (1024, 576)
        player.lib.vx_resize(player.handle, 640, 360)
        player.lib.vx_fit(player.handle)
        assert player.size[:2] == (640, 360)


def test_sdl_virtual_controller_routing_and_hot_unplug(monkeypatch):
    import ctypes as ct

    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    monkeypatch.setenv("SDL_RENDER_DRIVER", "software")
    with Player(Mode("av1", 720, 60, "balanced")) as player:
        lib, handle = player.lib, player.handle
        num, ptr = ct.c_int, ct.c_void_p

        # Elsewhere the symbols of linked libraries are visible through the player's own.
        source = ct.CDLL(str(Path(lib._name).with_name("SDL2.dll"))) if sys.platform == "win32" else lib

        def sdl(name, result, *args):
            function = getattr(source, "SDL_" + name)
            function.argtypes, function.restype = args, result
            return function

        # SDL_INIT_GAMECONTROLLER. Never open a user's own controller here.
        assert sdl("InitSubSystem", num, num)(0x2000) == 0
        if sdl("NumJoysticks", num)():
            pytest.skip("The virtual pad test requires an empty SDL input environment")
        index = sdl("JoystickAttachVirtual", num, num, num, num, num)(1, 6, 21, 0)
        assert index >= 0
        pad = sdl("JoystickOpen", ptr, num)(index)
        assert pad
        axis = sdl("JoystickSetVirtualAxis", num, ptr, num, ct.c_int16)
        button = sdl("JoystickSetVirtualButton", num, ptr, num, ct.c_uint8)
        update = sdl("GameControllerUpdate", None)
        state = (num * 6)()

        def read(flight):
            update()
            assert lib.vx_pad(handle, flight, state) == 1
            return state[:5]

        try:
            lib.vx_controllers(handle)
            assert read(True) == [0] * 5
            for i, position in enumerate((16000, -14000, 20000, -18000, 0, 30000)):
                assert axis(pad, i, position) == 0
            assert button(pad, 6, 1) == button(pad, 4, 1) == 0  # Start, Back
            assert read(True) == [16000, -14000, 1, 1, 1]
            assert read(False) == [20000, -18000, 1, 0, 1]
            assert button(pad, 3, 1) == button(pad, 13, 1) == 0  # Y, D-pad left
            assert read(False) == [-32767, -18000, 1, 1, 1]
        finally:
            sdl("JoystickClose", None, ptr)(pad)
            assert sdl("JoystickDetachVirtual", num, num)(index) == 0
        for _ in range(64):
            if lib.vx_poll(handle, state) == 7:
                break
        else:
            pytest.fail("No controller removal event")
        assert lib.vx_pad(handle, False, state) == 0
