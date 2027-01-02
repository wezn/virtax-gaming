"""Start the host desktop's next encoder while the current one is still playing."""

import asyncio
import contextlib
import logging
import signal
from contextlib import AsyncExitStack
from functools import partial

from tools import gamecast, slipstream
from tools.launcher import avc, live_video
from tools.launcher.quality import AV1, AV1_DEEP, STREAMS, desktop_rates, scaled_rate


# A screen capture can't wait for its first frame request like a VM's. Pause the
# whole process instead and start a new sequence after capture resumes.
# FFmpeg also leaves such a gap while NVENC starts. The limit keeps a capture
# that is slow for good from sending only keyframes.
def gap_seconds(fps):
    return 2.5 / min(60, fps)


def after_pause(fps):
    gap = f"gt(t-ld(0),{gap_seconds(fps):.3f})"
    trigger = gap
    if fps > 60:
        # At high rates capture_args timestamps pictures in the filter.
        # Up to three already grabbed before SIGSTOP can acquire fresh
        # times after SIGCONT, even with a one-packet input queue. Store
        # the next frame number in register 1. A new gap starts over.
        trigger = f"gt(n,0)*eq(n,st(1,if({gap},n+3,ld(1))))"
    return ["-force_key_frames", f"expr:lt(n_forced,4)*{trigger}+0*st(0,t)", "-forced-idr", "1"]


def encoding(codec, fps, size, bitrate, *, height=None):
    if codec not in AV1:
        return avc.encoder_args(fps, size, bitrate, height=height), avc.access_units
    args = gamecast.av1(fps, "bgr0", size=size, bitrate=bitrate, height=height, deep=codec == AV1_DEEP)
    return args, gamecast.ivf_frames


def independent(codec, packet):
    """Only a keyframe carries its own sequence header."""
    if codec not in AV1:
        # Walk NAL units up to the first slice. NVENC may start with a delimiter.
        start = packet.find(b"\0\0\1")
        while 0 <= start < len(packet) - 3:
            kind = packet[start + 3] & 31
            if kind in (1, 5):
                return kind == 5
            start = packet.find(b"\0\0\1", start + 3)
        return False
    # NVENC writes an empty temporal delimiter, then the sequence header.
    return packet.startswith((b"\x12\0\x0a", b"\x12\0\x08"))


class DesktopVideo:
    """An encoder, started early if a change is coming. It serves one connection."""

    def __init__(self):
        self.stack = AsyncExitStack()
        self.key = self.process = None

    async def close(self):
        self.key = None
        await self.stack.aclose()

    def detach(self):
        """Stop capturing at once. The process exits in close()."""
        if self.process and self.process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.process.kill()

    async def open(self, codec, fps, size, args, frames, *flags):
        self.process = await self.stack.enter_async_context(
            slipstream.process(
                *gamecast.capture_args(fps, size), *flags, *args, stdin=asyncio.subprocess.DEVNULL
            )
        )
        return frames(self.process.stdout)

    async def prepare(self, *, size, codec, fps, quality, scaled=None, rates=None):
        rates = rates or STREAMS[size[1]]
        bitrate = scaled_rate(scaled, fps) if scaled else rates[fps][quality]
        args, frames = encoding(codec, fps, size, bitrate, height=scaled)
        try:
            self.packets = await self.open(codec, fps, size, args, frames, *after_pause(fps))
            await anext(self.packets)
            # Also pass the gap left by NVENC. Otherwise its keyframe could be
            # taken for the one after the pause, and show an old picture.
            for _ in range(8):
                if independent(codec, await anext(self.packets)):
                    break
            self.process.send_signal(signal.SIGSTOP)
            # FFmpeg rounds times to whole pictures, and the first one after
            # the pause can count as late. Leave more than the gap it needs.
            self.ready_at = asyncio.get_running_loop().time() + 2 * gap_seconds(fps)
            self.key = codec, fps, args
        except (OSError, EOFError, ValueError, StopAsyncIteration):
            logging.warning("Will start the desktop encoder after the change", exc_info=True)
        finally:
            if self.key is None:
                await self.close()

    async def resume(self, codec):
        """Skip what was captured just before the pause. It is old by now."""
        await asyncio.sleep(self.ready_at - asyncio.get_running_loop().time())
        self.process.send_signal(signal.SIGCONT)
        for _ in range(8):
            packet = await anext(self.packets)
            if independent(codec, packet):
                break
        else:
            # The session then starts a new encoder in the same mode.
            raise gamecast.EncoderUnavailable("No keyframe after the pause")
        yield packet
        async for packet in self.packets:
            yield packet

    async def send(self, codec, ws, fps, pending, size, *, bitrate, software=False, height=None):
        if software:
            await self.close()
            await avc.h264_video(ws, fps, pending, size, bitrate=bitrate, software=True, height=height)
            return
        args, frames = encoding(codec, fps, size, bitrate, height=height)
        if self.key == (codec, fps, args) and self.process.returncode is None:
            self.key = None
            packets = self.resume(codec)
        else:
            await self.close()
            packets = await self.open(codec, fps, size, args, frames)
        await gamecast.send_frames(ws, fps, pending, packets)


async def stream(ws, size, *, fps, codec, quality, fast=None):
    """Play the host desktop and keep it moving through changes of rate and size."""
    rates = desktop_rates(size[1], codec, fast)
    prime = partial(DesktopVideo.prepare, size=size, rates=rates)
    live = live_video.LiveVideo(DesktopVideo(), (), DesktopVideo, prime, codec, rates=rates)
    await gamecast.windows(ws, fps, size=size, capture=partial(live.capture, quality=quality, on_tune=None))
