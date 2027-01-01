"""The next desktop encoder waits, paused, and never shows a picture from before the pause."""

import asyncio
import signal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from tools import gamecast
from tools.launcher import desktop_video
from tools.launcher.desktop_video import DesktopVideo, independent

SIZE = 1920, 1080
AV1_KEY, AV1_DELTA = b"\x12\0\x0a\x0b" + bytes(20), b"\x12\0\x32\x40" + bytes(20)
AVC_KEY = b"\0\0\0\1\x09\x10" + b"\0\0\0\1\x67\x64" + b"\0\0\0\1\x68\xee" + b"\0\0\1\x65\x88"
AVC_DELTA = b"\0\0\0\1\x09\x30" + b"\0\0\0\1\x41\x9a"


@pytest.mark.parametrize(
    "codec, key, delta", [("av1-10", AV1_KEY, AV1_DELTA), ("h264", AVC_KEY, AVC_DELTA)]
)
def test_keyframes_are_found_without_a_decoder(codec, key, delta):
    assert independent(codec, key)
    assert not independent(codec, delta)
    assert not independent(codec, b"")


def fake(monkeypatch, *packets):
    """FFmpeg that has already written these packets, and anything added later."""
    queue = asyncio.Queue()
    for packet in packets:
        queue.put_nowait(packet)
    started, closed = [], []
    process = SimpleNamespace(returncode=None, stdout=queue, send_signal=Mock(), kill=Mock())

    class Running:
        def __init__(self, *args, **kw):
            started.append(args)

        async def __aenter__(self):
            return process

        async def __aexit__(self, *error):
            closed.append(True)

    async def frames(queue):
        while (packet := await queue.get()) is not None:
            yield packet

    monkeypatch.setenv("DISPLAY", ":1")
    monkeypatch.setattr(desktop_video.slipstream, "process", Running)
    monkeypatch.setattr(gamecast, "ivf_frames", frames)
    return process, queue, started, closed


async def test_a_prepared_encoder_pauses_and_starts_at_a_new_keyframe(monkeypatch):
    process, queue, started, closed = fake(monkeypatch, AV1_KEY, AV1_DELTA, AV1_KEY)
    video = DesktopVideo()
    await video.prepare(size=SIZE, codec="av1", fps=60, quality="economy", scaled=900)
    process.send_signal.assert_called_once_with(signal.SIGSTOP)
    assert video.key and "-force_key_frames" in started[0]
    # The keyframe from NVENC's own start is already gone. One more picture was
    # still in the encoder when it paused. It would show the past.
    assert queue.empty()
    fresh = AV1_KEY + b"new"
    for packet in (AV1_DELTA, fresh, AV1_DELTA, None):
        queue.put_nowait(packet)
    sent = []

    async def send_frames(ws, fps, pending, packets):
        sent.extend([packet async for packet in packets])

    monkeypatch.setattr(gamecast, "send_frames", send_frames)
    await video.send("av1", "ws", 60, set(), SIZE, bitrate=5, height=900)
    assert process.send_signal.call_args.args == (signal.SIGCONT,)
    assert sent == [fresh, AV1_DELTA] and len(started) == 1
    # A second connection gets its own process, never this one's pictures.
    queue.put_nowait(None)
    await video.send("av1", "ws", 60, set(), SIZE, bitrate=5, height=900)
    assert len(started) == 2 and closed == [True] and "-force_key_frames" not in started[1]


async def test_a_prepared_encoder_without_a_new_keyframe_is_replaced(monkeypatch):
    _, queue, *_ = fake(monkeypatch, AV1_KEY, AV1_DELTA, AV1_KEY)
    video = DesktopVideo()
    await video.prepare(size=SIZE, codec="av1", fps=60, quality="high")
    for _ in range(9):
        queue.put_nowait(AV1_DELTA)
    with pytest.raises(gamecast.EncoderUnavailable):
        await anext(video.resume("av1"))


async def test_a_different_mode_discards_the_prepared_encoder(monkeypatch):
    *_, started, closed = fake(monkeypatch, AV1_KEY, AV1_DELTA, AV1_KEY)
    monkeypatch.setattr(gamecast, "send_frames", AsyncMock())
    video = DesktopVideo()
    await video.prepare(size=SIZE, codec="av1", fps=60, quality="high")
    await video.send("av1", "ws", 60, set(), SIZE, bitrate=18)
    assert closed == [True] and len(started) == 2


async def test_a_failed_or_fast_encoder_starts_after_the_change_instead(monkeypatch):
    _, queue, started, closed = fake(monkeypatch)
    video = DesktopVideo()
    await video.prepare(size=SIZE, codec="av1", fps=120, quality="high")
    assert video.key is None and not started
    queue.put_nowait(None)
    await video.prepare(size=SIZE, codec="av1", fps=60, quality="high")
    assert video.key is None and closed == [True]


async def test_stopping_the_capture_kills_a_paused_process(monkeypatch):
    process, *_ = fake(monkeypatch, AV1_KEY, AV1_DELTA, AV1_KEY)
    video = DesktopVideo()
    video.detach()
    await video.prepare(size=SIZE, codec="av1", fps=60, quality="high")
    video.detach()
    process.kill.assert_called_once_with()
