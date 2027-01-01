"""Separate Vector Range hit-to-sound check. Never reads audio from a device."""

import asyncio
import struct
import time

from .benchmark import Invalid


def onset(packet):
    """First left-channel PCM sample above 64/32768, in milliseconds."""
    if packet.opus or len(packet.data) != 1920:
        raise Invalid("Use balanced stereo PCM for the hit check")
    for index, (left, _) in enumerate(struct.iter_unpack("<hh", packet.data)):
        if abs(left) > 64:
            return index / 48
    return None


class Hits:
    """Record only timings. A first point on the score bar confirms a hit."""

    def __init__(self):
        self.reset = asyncio.Event()
        self.confirmed = asyncio.Event()
        self.hit = None

    def picture(self, player, drawn):
        if self.reset.is_set() and (self.hit is None or self.hit["draw"] is not None):
            return
        scored = player.rgb(690, 75)[1] > 160
        if not scored:
            self.reset.set()
        elif self.hit and self.hit["draw"] is None:
            self.hit["draw"] = drawn
            self.confirmed.set()

    def audio(self, packet, scheduled):
        if self.hit and self.hit["sound"] is None and (offset := onset(packet)) is not None:
            self.hit["sound"] = scheduled + offset

    async def exercise(self, playback, count):
        results = []
        for i in range(count):
            self.reset.clear()
            for down in (True, False):
                for event in await playback.key(21, down):  # R centers the target and resets the score.
                    await playback.send(event)
            async with asyncio.timeout(2):
                await self.reset.wait()
            # Separate the 50 ms sound and its trailing audio packets from
            # the next attempt. Vary phase against the frame clock.
            await asyncio.sleep((145 + (17 * i) % 43) / 1000)
            self.confirmed.clear()
            self.hit = {"at": time.perf_counter_ns() / 1e6, "draw": None, "sound": None}
            for down in (True, False):
                for event in playback.controls.button(0, down, 960, 540, 1920, 1080):
                    await playback.send(event)
                if down:
                    await asyncio.sleep(0.035)
            async with asyncio.timeout(2):
                await self.confirmed.wait()
            await asyncio.sleep(0.25)
            results.append(self.hit)
            self.hit = None
        return results
