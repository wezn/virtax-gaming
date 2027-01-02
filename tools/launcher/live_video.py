"""Keep the current video moving while the next encoder initializes."""

import asyncio
import itertools
import logging
from functools import partial

from tools import gamecast
from tools.launcher import session
from tools.launcher.quality import STREAMS, scaled_rate


async def after_opening(pending, *, first_update=None):
    """Time the first live capture after a verified, preloaded picture."""
    if not isinstance(pending, gamecast.FrameWindow):
        return
    try:
        # Decoder startup can span several render ticks. Bound the wait
        # for presentation so a slow link still gets a continuous stream.
        async with asyncio.timeout(0.032):
            await pending.drained.wait()
        if first_update is None:
            # Range samples its guest input queue on the next request.
            # Give controls sent with the ack a third of a 120 Hz tick
            # to reach it through the separate input tunnel.
            await asyncio.sleep(1 / 360)
        else:
            # Slipstream reports when the idle scene first changes.
            # Wait at most one tick if the player has not moved yet.
            async with asyncio.timeout(1 / 120):
                await first_update.wait()
    except TimeoutError:
        pass


class LiveVideo:
    """Own one active encoder and at most one starting or retiring encoder."""

    def __init__(self, video, args, make, prime, codec, *, rates=None):
        self.rates = rates
        self.video = video
        self.args = args
        self.make = make
        self.prime = prime
        self.codec = codec
        self.starting = self.next = self.retiring = None
        self.prediction = self.exiting = None

    def ready(self, fps, quality, scaled=None, *, overlap=False):
        # A real stall interrupts the current stream immediately. Its
        # next encoder may start while that one, already detached from the
        # game, exits. Otherwise wait for a retired encoder to stop.
        if self.retiring and not overlap:
            if not self.retiring.done():
                return False
            self.retiring.result()
            self.retiring = None
        if self.starting is None:
            self.next = self.make()
            if self.next is None:
                return True
            self.starting = asyncio.create_task(self.prepare(self.next, fps, quality, scaled))
        return self.starting.done()

    async def prepare(self, video, fps, quality, scaled):
        try:
            # Older VMMs accept the next socket only after the first
            # disconnects. Bound the wait and allow a normal switch.
            async with asyncio.timeout(1.1):
                await self.prime(video, codec=self.codec, fps=fps, quality=quality, scaled=scaled)
        except Exception:
            logging.warning("Will initialize the new video mode after the switch", exc_info=True)
            await video.close()

    async def joined(self):
        if self.retiring:
            await asyncio.shield(self.retiring)
            self.retiring = None

    async def abandon(self, *, overlap=False):
        if self.starting:
            await self.joined()
            task, video = self.starting, self.next
            self.starting = self.next = None
            task.cancel()

            async def release():
                await asyncio.gather(task, return_exceptions=True)
                await video.close()

            # A disconnect can race an in-progress teardown. Keep one
            # reference until capture() has joined it, even on cancellation.
            self.retiring = asyncio.create_task(release())
            if not overlap:
                await asyncio.shield(self.retiring)
                self.retiring = None

    def anticipate(self, pending, fps, height, bitrate):
        """Use an otherwise idle encoder while the last slow frames drain."""
        if pending.selection or not pending.recovery or pending.recovery.choice:
            return True
        if len(pending.history) < 3:
            return False
        # The first slow interval may include a change of route or a hold.
        # Both of the latest must be too slow for the current stream. The
        # full window still makes the final decision, with the same rule,
        # even if this prediction is already primed. Use the slower of the
        # two because that decision also looks at the end of the queue.
        rate = bitrate
        for (before, _), (after, size) in itertools.pairwise(list(pending.history)[-3:]):
            if size < 1024 or size * 8e-6 >= 0.85 * bitrate * (after - before):
                return False
            rate = min(rate, size * 8e-6 / (after - before))
        if pending.inflight * 8e-6 / rate < 0.03:
            return False
        if choice := pending.recovery.reduce(rate):
            self.prediction = self.target(height, *choice)
            self.ready(*choice, overlap=True)
        return True

    def target(self, height, hz, quality, scaled):
        rates = self.rates or STREAMS[height]
        return hz, scaled, scaled_rate(scaled, hz) if scaled else rates[hz][quality]

    def chosen(self, pending, height):
        """Keep an encoder already starting for this drop if the queue stalls first."""
        recovery = pending.recovery
        if not self.starting or self.retiring or pending.selection:
            return False
        if not recovery or not recovery.choice or not recovery.lowering:
            return False
        self.prediction = self.target(height, *recovery.choice)
        return True

    async def send(self, codec, ws, fps, pending, size, **kwargs):
        if self.starting:
            if self.prediction == (fps, kwargs.get("height"), kwargs.get("bitrate")):
                await self.starting
                self.video, self.starting, self.next = self.next, None, None
            else:
                await self.abandon(overlap=True)
        elif self.exiting is self.video:
            # Reusing the encoder that stalled. Let its old process exit.
            await self.joined()
        self.prediction = self.exiting = None
        current = self.video
        stalled = keep = False
        try:
            await current.send(*self.args, codec, ws, fps, pending, size, **kwargs)
        except gamecast.PlaybackStalled:
            if self.starting and self.starting.done() and self.next.key:
                # Detach the old capture source first. Its GPU teardown
                # can overlap delivery of the new encoder's keyframe.
                self.starting.result()
                current.detach()
                self.retiring = asyncio.create_task(current.close())
                self.video, self.starting, self.next = self.next, None, None
            else:
                stalled = True
                keep = self.chosen(pending, size[1])
                if keep or not self.starting:
                    # Closing FFmpeg takes about as long as draining the
                    # queue. Use that time to start its replacement.
                    current.detach()
                    self.exiting = current
                    self.retiring = asyncio.create_task(current.close())
            raise
        finally:
            if current is self.video and not (stalled and self.retiring):
                await current.close()
            if not keep:
                await self.abandon()
            if stalled:
                pending.during_drain = partial(self.anticipate, pending, fps, size[1], kwargs["bitrate"])

    async def capture(self, ws, fps, pending, size, *, quality, on_tune):
        pending.switch_ready = self.ready
        try:
            await session.capture(
                ws,
                fps,
                pending,
                size,
                codec=self.codec,
                quality=quality,
                on_tune=on_tune,
                prefer_motion=True,
                rates=self.rates,
                av1=partial(self.send, self.codec),
                h264=partial(self.send, "h264"),
            )
        finally:
            pending.switch_ready = None
            pending.during_drain = None
            await self.abandon(overlap=True)
            try:
                if self.retiring:
                    await self.retiring
            finally:
                await self.video.close()
