"""Generate original, deterministic software-encoded VM packets without a server."""

import asyncio
import struct
import subprocess
from contextlib import asynccontextmanager
from unittest.mock import patch

from tools import gamecast
from tools.launcher import avc

from .access import Access


def pattern(mode, card=False):
    size = f"{mode.width}x{mode.height}"
    source = f"testsrc2=size={size}:rate={mode.fps}"
    if card:
        source = (
            f"color=c=0x0c182c:size={size}:rate={mode.fps}"
            ",drawbox=x=iw/4:y=ih/4:w=iw/2:h=ih/2:color=0x314b6d:t=fill"
            ",drawbox=x=iw/4:y=ih/4:w=iw/2:h=ih/2:color=0x13debd:t=fill:enable='mod(n,2)'"
        )
    source += (
        ",drawbox=x=iw/3-14:y=ih*75/1080-14:w=28:h=28:color=black:t=fill"
        ",drawbox=x=iw/3-14:y=ih*75/1080-14:w=28:h=28:color=white:t=fill:enable='mod(n,2)'"
    )
    return source


async def video(mode, count, *, flight=False, mbps=8, card=False):
    """Use the sender's own IVF/AVI readers. Never record a player's stream."""
    source = pattern(mode, card)
    if mode.codec == "av1":
        encoder = "-c:v libaom-av1 -usage realtime -cpu-used 8 -lag-in-frames 0 -tiles 2x2 -f ivf"
        reader = gamecast.ivf_frames
    else:
        encoder = "-c:v libx264 -preset ultrafast -tune zerolatency -bf 0 -f avi"
        reader = avc.access_units
    command = [
        "ffmpeg",
        "-nostdin",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        source,
        "-frames:v",
        str(count),
        "-threads",
        "2",
        "-g",
        str(1 if card else 2 * mode.fps),
        "-b:v",
        f"{mbps}M",
        "-colorspace",
        "bt709",
        "-color_range",
        "tv",
        *encoder.split(),
        "pipe:1",
    ]
    raw = await asyncio.to_thread(subprocess.check_output, command, timeout=120)
    stream = asyncio.StreamReader()
    stream.feed_data(raw)
    stream.feed_eof()
    frames = reader(stream)
    packets = []
    try:
        for sequence in range(1, count + 1):
            data = struct.pack("<BI", 8 if flight else 1, sequence)
            if flight:
                data += struct.pack("<IIIBBBB", sequence - 1, 0, 0, 0, 0, 16 * ((sequence - 1) % 2), 0)
            packets.append(data + await anext(frames))
    finally:
        await frames.aclose()
    return packets


@asynccontextmanager
async def simulated(*, frame):
    """A fresh provider with in-process VM doubles and no host units."""
    from tools.launcher import accounts_fixture, players

    # A real player server retires orphaned units on startup. An empty
    # throwaway account store can never own a systemd unit on this host.
    with patch.object(players, "player_vms", list):
        async with accounts_fixture.stack(frame=frame) as stack:
            yield stack


async def authorized(stack, account, *, games=None):
    from tools.launcher import accounts_fixture as fx

    async with fx.Browser(stack) as browser:
        result, _ = await browser.sign_in(
            account, invite=stack.invite(games) if games else None, remember=False
        )
        if result != 302 or not browser.csrf:
            raise RuntimeError("Local test sign-in failed")
        return Access(stack.origin, browser.cookie().value, account=True)
