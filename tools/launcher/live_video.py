"""Keep the current VM video moving while the next encoder initializes."""

import asyncio
import logging
from functools import partial

from tools import gamecast
from tools.launcher import session
from tools.launcher.quality import STREAMS, smaller_picture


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

    def __init__(self, video, args, make, prime, codec):
        self.video = video
        self.args = args
        self.make = make
        self.prime = prime
        self.codec = codec
        self.starting = self.next = self.retiring = None
        self.prediction = None

    def ready(self, fps, quality, scaled=None):
        # A real stall interrupts the current stream immediately. Its
        # next encoder may only start once the old one has stopped.
        if self.retiring:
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

    async def abandon(self, *, overlap=False):
        if self.starting:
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

    def anticipate(self, pending, fps, height, scaled):
        """Use an otherwise idle encoder while the last slow frames drain."""
        if pending.selection or not pending.recovery or pending.recovery.choice:
            return True
        if len(pending.history) < 3:
            return False
        last, size = pending.history[-1]
        previous = pending.history[-2][0]
        interval = last - previous
        # The first slow interval may include a change of route. Use
        # the following one for a prediction and the full window for
        # the final decision, even if the prediction is already primed.
        if min(interval, previous - pending.history[-3][0]) < max(0.030, 1.75 / fps) or size < 1024:
            return False
        rate = size * 8e-6 / interval
        floor = min(60, fps)
        if rate >= STREAMS[height][floor]["economy"] or pending.inflight * 8e-6 / rate < 0.08:
            return False
        if smaller := smaller_picture(scaled or height, rate):
            self.prediction = floor, smaller
            self.ready(floor, "economy", smaller)
        return True

    async def send(self, codec, ws, fps, pending, size, **kwargs):
        if self.starting:
            if self.prediction == (fps, kwargs.get("height")):
                await self.starting
                self.video, self.starting, self.next = self.next, None, None
            else:
                await self.abandon(overlap=True)
        self.prediction = None
        current = self.video
        stalled = False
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
            raise
        finally:
            if current is self.video:
                await current.close()
            await self.abandon()
            if stalled:
                pending.during_drain = partial(self.anticipate, pending, fps, size[1], kwargs.get("height"))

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
                av1=partial(self.send, "av1"),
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
