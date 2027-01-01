"""Generate original, deterministic software-encoded VM packets without a server."""

import asyncio
import struct
import subprocess

from tools import gamecast
from tools.launcher import avc


async def video(mode, count, *, flight=False, mbps=8, card=False):
    """Use the sender's own IVF/AVI readers. Never record a player's stream."""
    size = f"{mode.width}x{mode.height}"
    source = f"testsrc2=size={size}:rate={mode.fps}"
    if card:
        source = f"color=black:size={size}:rate={mode.fps}"
    source += (
        ",drawbox=x=iw/3-14:y=ih*75/1080-14:w=28:h=28:color=black:t=fill"
        ",drawbox=x=iw/3-14:y=ih*75/1080-14:w=28:h=28:color=white:t=fill:enable='mod(n,2)'"
    )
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
        str(2 * mode.fps),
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
