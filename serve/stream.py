"""Choose lossless updates from the pictures delivered to one socket and channel."""

import asyncio
from dataclasses import dataclass

from .game import Frame, Region, delta_frame


@dataclass(frozen=True)
class Reference:
    sha: str
    region: Region | None


class Channel:
    """Mirror the browser's reference and last packet, including poses it skipped painting."""

    def __init__(self):
        self.base: Reference | None = None
        self.last: Reference | None = None

    def reference(self, area, pan):
        if not area or (area.pan and not pan):
            return None
        for ref in (self.base, self.last):
            if ref and area.base == ref.sha:
                return ref
        if pan:
            # This socket opened mid-move or missed a camera position while
            # writing to a slow viewer. Prefer a fixed base over chaining poses.
            for ref in (self.base, self.last):
                if ref and ref.region and ref.region.turn == area.turn:
                    return ref
        return None

    async def picture(self, frame: Frame, *, pan: bool, webp: bool):
        area = frame.region
        base = self.reference(area, pan)
        # Hold only shared images, never a socket's re-encoded copy.
        self.last = Reference(frame.sha, area if pan else None)
        if not base:
            self.base = self.last
            data = await asyncio.to_thread(lambda: frame.complete.lossless) if area else frame.lossless
            return data, None
        if base.sha != area.base:
            frame = await asyncio.to_thread(delta_frame, area.full, frame.sha, (base.sha, base.region.full))
            area = frame.region
        region = {"x": area.x, "y": area.y, "scale": area.scale, "previous": base is not self.base}
        self.base = base
        if area.pan:
            region["pan"] = area.pan
        if area.gap:
            region["gap"] = area.gap
        if not webp and frame.lossless.startswith(b"RIFF"):
            return await asyncio.to_thread(lambda: frame.png_patch), region
        return frame.lossless, region
