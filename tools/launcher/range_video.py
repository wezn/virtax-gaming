"""A single-use, preloaded encoder for the offline game VM."""

import asyncio
import logging
from contextlib import AsyncExitStack
from functools import partial

from tools import gamecast, venus
from tools.launcher import avc
from tools.launcher.live_video import LiveVideo, after_opening
from tools.launcher.quality import AV1, AV1_DEEP, RATES, scaled_rate


def encoding(codec, fps, bitrate, **kwargs):
    if codec not in AV1:
        return avc.encoder_args(fps, (1920, 1080), bitrate, pixel_format="nv12", **kwargs), avc.access_units
    args = gamecast.av1(fps, "nv12", bitrate=bitrate, fast=fps > 60, deep=codec == AV1_DEEP, **kwargs)
    return args, gamecast.ivf_frames


class RangeVideo:
    """An unused encoder may serve one connection. Never recycle a player's pixels."""

    def __init__(self, direct=None):
        self.direct = direct
        self.stack = AsyncExitStack()
        self.key = None
        self.opening = None

    async def close(self):
        self.key = None
        self.opening = None
        await self.stack.aclose()

    async def prepare(self, worker, vm, *, fps, codec, quality, paused=False, scaled=None):
        await self.close()
        if paused and not self.direct:
            return
        bitrate = scaled_rate(scaled, fps) if scaled else RATES[1080][fps][quality]
        args, frames = encoding(codec, fps, bitrate, height=scaled)
        try:
            # A fresh VM primes the capture path and encoder together.
            # A paused session can only prime the host encoder.
            async with asyncio.timeout(5):
                self.process, self.packets, self.requests = await self.stack.enter_async_context(
                    venus.encoder(
                        worker, vm, fps, args, frames, direct=self.direct, prime=True, paused=paused
                    )
                )
            self.key = vm, fps, args
        except gamecast.EncoderUnavailable:
            # The GPU can reject an encoder even on a healthy local
            # socket. Keep that path for the retry and CPU fallback.
            logging.warning("Will retry the game encoder on connection")
        except (OSError, EOFError, ValueError, StopAsyncIteration):
            logging.warning("Will start video on connection", exc_info=True)
            if not paused:
                self.direct = None
        finally:
            if self.key is None:
                await self.close()

    async def capture_opening(self):
        """Keep the verified, untouched game's first independent picture for Play."""
        if self.key is None:
            return
        try:
            async with asyncio.timeout(3):
                self.requests.write(b"f")
                await self.requests.drain()
                self.opening = await anext(self.packets)
        except (OSError, EOFError, ValueError, StopAsyncIteration, gamecast.EncoderUnavailable):
            logging.warning("Will capture the first picture on connection", exc_info=True)
            await self.close()

    async def from_opening(self, pending):
        picture, self.opening = self.opening, None
        yield picture
        await after_opening(pending)
        self.requests.write(b"ff")
        await self.requests.drain()
        async for packet in self.packets:
            yield packet
            self.requests.write(b"f")
            await self.requests.drain()

    def detach(self):
        if isinstance(getattr(self, "requests", None), venus.FrameRequests):
            self.requests.disconnect()

    async def send(self, worker, vm, codec, ws, fps, pending, size, *, bitrate, **kwargs):
        args, frames = encoding(codec, fps, bitrate, **kwargs)
        try:
            if self.key == (vm, fps, args) and self.process.returncode is None:
                self.key = None
                if self.opening is not None:
                    await gamecast.send_frames(ws, fps, pending, self.from_opening(pending))
                else:
                    await venus.relay(ws, fps, pending, self.packets, self.requests)
            else:
                await self.close()
                await venus.video(
                    worker, vm, ws, pending, fps, encoder_args=args, frames=frames, direct=self.direct
                )
        except gamecast.EncoderUnavailable:
            # A rejected encoder does not change the VM's video transport.
            raise
        except OSError:
            # Retry a failed dedicated connection over the standard tunnel.
            # Never splice streams after sending a reference frame.
            self.direct = None
            raise

    async def stream(
        self,
        worker,
        vm,
        ws,
        *,
        fps,
        codec,
        quality,
        on_tune=None,
        on_usage=None,
        on_detach=None,
        desktop=False,
    ):
        live = LiveVideo(
            self,
            (worker, vm),
            lambda: RangeVideo(self.direct) if self.direct else None,
            partial(RangeVideo.prepare, worker=worker, vm=vm, paused=True),
            codec,
        )
        capture = partial(live.capture, quality=quality, on_tune=on_tune)
        await venus.play(
            worker,
            vm,
            ws,
            fps,
            capture=capture,
            on_usage=on_usage,
            on_detach=on_detach,
            desktop=desktop,
        )
