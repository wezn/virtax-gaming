import pytest

from . import formats
from .formats import Formats
from .media import DecodeError, MediaError

ALL = {"av1-10": ["cpu"], "av1": ["cpu"], "h264-52": ["cpu"]}


def test_software_decodes_every_format_here():
    assert Formats.probe(("cpu",)).found == ALL
    assert Formats.probe(("missing",)).found == {}


def test_driver_that_opens_but_cannot_decode_is_skipped(monkeypatch):
    real = formats.Player

    class Broken(real):
        def decode(self, picture):
            if self.mode.codec == "av1-10":
                raise DecodeError("Opened, then refused the picture")
            return super().decode(picture)

    monkeypatch.setattr(formats, "Player", Broken)
    assert "av1-10" not in Formats.probe(("cpu",)).found


@pytest.mark.parametrize(
    "found,fps,chosen,expected",
    [
        (ALL, 60, "auto", ["av1-10", "av1", "h264"]),
        # Software decoding of 10-bit is too slow to choose for 120 fps.
        (ALL, 120, "auto", ["av1", "h264-52", "av1-10"]),
        ({**ALL, "av1-10": ["cuda", "cpu"], "av1": ["cuda"]}, 120, "auto", ["av1-10", "av1", "h264-52"]),
        # An older GPU that only decodes H.264 still saves the CPU.
        ({**ALL, "h264-52": ["vaapi", "cpu"]}, 60, "auto", ["h264", "av1-10", "av1"]),
        (ALL, 60, "h264", ["h264", "av1-10", "av1"]),
        (ALL, 120, "av1-10", ["av1-10", "av1", "h264-52"]),
        ({"h264-52": ["cpu"]}, 60, "av1-10", ["h264"]),
        ({}, 60, "auto", []),
    ],
)
def test_order_prefers_hardware_then_quality(found, fps, chosen, expected):
    assert Formats(found).order(fps, chosen) == expected


async def test_playback_falls_back_to_a_format_that_decodes(monkeypatch):
    """A simulated decoder rejects 10-bit pictures after the stream has started."""
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from .access import Game, Session
    from .playback import Playback, play
    from .protocol import Mode

    game = Game("range", Mode("av1-10", 1080, 120, "balanced"), {})
    tried = []

    @asynccontextmanager
    async def attach(selected, command):
        tried.append((selected.mode.codec, player.decoder))
        yield None, Session("0" * 16, "1" * 16)

    async def run(self, ws):
        if self.game.mode.codec == "av1-10":
            raise DecodeError("Rejected")

    async def resume(game, previous):
        return {"sid": previous.sid, "lastViewer": previous.viewer}

    monkeypatch.setattr(Playback, "run", run)
    player = SimpleNamespace(backend="cuda", decoder="auto")

    def configure(mode):
        player.backend = "cpu" if player.decoder == "cpu" else "cuda"

    player.configure = configure
    api = SimpleNamespace(attach=attach, resume=resume)
    await play(api, game, player, command={}, formats=["av1-10", "av1"])
    assert tried == [("av1-10", "auto"), ("av1-10", "cpu"), ("av1", "cpu")]
    with pytest.raises(MediaError):
        await play(api, game, player, command={})
