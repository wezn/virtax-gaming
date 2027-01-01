"""Only synthetic, CPU-decoded pictures. No VM or Chromium is required."""

import struct
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from . import vm_colors as colors
from .benchmark import Invalid
from .fixtures import video
from .protocol import Mode, Stream


@pytest.mark.parametrize("codec", ["h264-52", "av1"])
async def test_reference_planes_and_headers(codec):
    mode = Mode(codec, 720, 60, "balanced")
    video_data = [p[5:] for p in await video(mode, 60)]
    container, payload = colors.elementary(mode, video_data)
    if codec == "av1":
        assert container == "ivf" and payload[:4] == b"DKIF"
        assert struct.unpack_from("<IQ", payload, 32) == (len(video_data[0]), 0)
    else:
        assert container == "h264" and payload == b"".join(video_data)
    meta, values = colors.reference(mode, video_data)
    assert meta["matrix"] == "bt709"
    assert len(values) == 43200 * 3
    with pytest.raises(Invalid):
        colors.elementary(mode, video_data[:-1])


def test_known_range_and_matrix():
    assert colors.color601(16, 128, 128) == [0, 0, 0]
    assert colors.color601(235, 128, 128) == [255, 255, 255]
    assert colors.color601(81, 90, 240) == [254, 0, 0]


def test_only_contiguous_video_payloads(monkeypatch):
    probe = colors.Sample()
    playback = SimpleNamespace(changes=0)
    stream = Stream(Mode("av1", 720, 60, "balanced"), flight=True)
    packet = stream.parse(b"\x08\x01\0\0\0" + bytes(16) + b"data", 0)
    probe.frame(playback, packet)
    assert probe.data == [b"data"]
    with pytest.raises(Invalid):
        probe.frame(playback, packet)
    packet = stream.parse(b"\x08\x02\0\0\0" + bytes(16) + b"next", 0)
    playback.changes = 1
    with pytest.raises(Invalid):
        probe.frame(playback, packet)
    playback.changes = 0
    monkeypatch.setattr(colors, "LIMIT", 7)
    with pytest.raises(Invalid):
        probe.frame(playback, packet)


async def test_motion_starts_after_ready_and_releases():
    playback = SimpleNamespace(ready=AsyncMock(), key=AsyncMock(side_effect=[[1], [2]]), send=AsyncMock())
    sample = colors.Sample()
    sample.release.set()
    sample.done.set()
    await sample.exercise(playback)
    assert [c.args for c in playback.key.await_args_list] == [(44, True), (44, False)]
    assert [c.args for c in playback.send.await_args_list] == [(1,), (2,)]
