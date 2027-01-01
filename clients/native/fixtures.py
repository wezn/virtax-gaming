"""Generate original, deterministic software-encoded VM packets without a server."""

import asyncio
import struct
import subprocess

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
    if card and mode.height == 1080:
        # The first score cell of Vector Range. Only the simulated guest
        # needs this second marker, at the same location as the real HUD.
        source += ",drawbox=x=678:y=63:w=24:h=24:color=white:t=fill:enable='mod(n,2)'"
    return source


async def video(mode, count, *, flight=False, mbps=8, card=False, game_colors=False, source=None, trc=None):
    """Use the sender's own IVF/AVI readers. Never record a player's stream."""
    source = source or pattern(mode, card)
    if mode.codec in ("av1", "av1-10"):
        encoder = "-c:v libaom-av1 -usage realtime -cpu-used 8 -lag-in-frames 0 -tiles 2x2 -f ivf"
        reader = gamecast.ivf_frames
    else:
        encoder = "-c:v libx264 -preset ultrafast -tune zerolatency -bf 0 -f avi"
        reader = avc.access_units
    # The historical software replay has only matrix and range tags. The
    # VM encoders also specify BT.709 primaries and the sRGB transfer curve.
    color = ["-colorspace", "bt709", "-color_range", "tv"]
    if game_colors:
        color[1] = "smpte170m"
        color.extend(["-color_primaries", "bt709", "-color_trc", "iec61966-2-1"])
    if trc:
        color.extend(["-color_trc", trc])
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
        *color,
        "-pix_fmt",
        "yuv420p10le" if mode.codec == "av1-10" else "yuv420p",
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


async def authorized(stack, account, *, games=None):
    from tools.launcher import accounts_fixture as fx

    async with fx.Browser(stack) as browser:
        result, _ = await browser.sign_in(
            account, invite=stack.invite(games) if games else None, remember=False
        )
        if result != 302 or not browser.csrf:
            raise RuntimeError("Local test sign-in failed")
        return Access(stack.origin, browser.cookie().value, account=True)
