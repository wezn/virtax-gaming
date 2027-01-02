"""Temporary."""

import asyncio
import os
import statistics
import sys

from .fixtures import video
from .media import Player
from .protocol import Mode, Stream


async def main():
    mode = Mode("h264", 1080, 60, "balanced")
    packets = await video(mode, 240, mbps=20)
    for turn in range(6):
        os.environ.pop("VIRTAX_COPY_VIDEO", None)
        if turn % 2:
            os.environ["VIRTAX_COPY_VIDEO"] = "1"
        stream, rows = Stream(mode), []
        try:
            with Player(mode, presenter="direct", decoder=sys.argv[1]) as player:
                for p in packets:
                    t = player.decode(stream.parse(p, 0))
                    player.draw(t)
                    player.read(5, 5, 1, 1)
                    player.present(t)
                    rows.append(t)
                    await asyncio.sleep(0.008)
        except Exception as e:
            print("timing", sys.argv[1], repr(e))
            return
        names = "decode_us", "download_us", "upload_us", "draw_us", "uploaded_bytes"
        medians = {n: statistics.median(getattr(r, n) for r in rows[10:]) for n in names}
        print("timing", "copied" if turn % 2 else "shared", medians, flush=True)


asyncio.run(main())
