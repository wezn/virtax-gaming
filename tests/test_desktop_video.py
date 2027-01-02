"""The next desktop encoder waits, paused, and never shows a picture from before the pause."""

import asyncio
import json
import shutil
import signal
import subprocess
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


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs FFmpeg")
@pytest.mark.parametrize("fps", [30, 60, 90, 120])
@pytest.mark.parametrize("again", [False, True])
def test_keyframes_after_capture_gaps(fps, again):
    # Exercise the real expression with two synthetic pauses, without
    # needing a display, a GPU or a process scheduler to hit exact ticks.
    source = ["-f", "lavfi", "-i", f"color=black:s=64x64:r={fps}"]
    gaps = r"setpts=PTS+gte(N\,5)*0.13/TB+gte(N\,13)*0.2/TB"
    if again:
        gaps += r"+gte(N\,7)*0.14/TB"
    encode = "-frames:v 24 -c:v mpeg4 -threads 1 -bf 0 -g 999 -f nut pipe:1".split()
    clip = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            *source,
            "-vf",
            gaps,
            "-fps_mode",
            "vfr",
            *desktop_video.after_pause(fps)[:2],
            *encode,
        ],
        timeout=10,
    )
    probe = "ffprobe -v error -threads 1 -show_entries frame=key_frame -of json -i pipe:0"
    frames = json.loads(subprocess.check_output(probe.split(), input=clip, timeout=10))["frames"]
    assert len(frames) == 24
    keys = [n for n, frame in enumerate(frames) if frame["key_frame"]]
    if fps > 60:
        assert keys == [0, 10 if again else 8, 16]
    else:
        assert keys == ([0, 5, 7, 13] if again else [0, 5, 13])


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


async def test_a_failed_encoder_starts_after_the_change_instead(monkeypatch):
    _, queue, _, closed = fake(monkeypatch)
    video = DesktopVideo()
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
