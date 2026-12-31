"""H.264 fallback for WebCodecs clients without an AV1 decoder."""

import struct

from tools import gamecast


async def access_units(reader):
    """Unwrap FFmpeg's single video stream. Each AVI chunk is one Annex B frame.

    With a raw H.264 pipe we had to wait for the *next* frame's delimiter to
    know where this frame ended. A non-seekable AVI pipe gives us the length
    first, saving one frame of latency without changing the browser protocol.
    """
    read = reader.readexactly
    header = await gamecast.encoder_header(reader, 12)
    if header[:4] != b"RIFF" or header[8:] != b"AVI ":
        raise ValueError("Expected an AVI stream")
    while True:
        kind, length = struct.unpack("<4sI", await read(8))
        if kind == b"LIST" and length == 0xFFFFFFFF:
            if await read(4) != b"movi":
                raise ValueError("Expected the AVI movie data")
            break
        if length > 1 << 20:
            raise ValueError("Oversized AVI header chunk")
        await read(length + length % 2)
    while True:
        kind, length = struct.unpack("<4sI", await read(8))
        if kind != b"00dc" or length > 16 << 20:
            raise ValueError("Invalid H.264 video chunk")
        if length:  # AVI may insert empty chunks at timestamp gaps.
            yield await read(length)
        if length % 2:
            await read(1)


def encoder_args(fps, size, bitrate, *, pixel_format="bgr0", software=False, height=None):
    height = height or size[1]
    level = "5.2" if height >= 1440 or fps > 60 else "4.2"
    if software:
        # Keep CPU costs bounded while the game is still running.
        encoder = f"""-fps_mode vfr -pix_fmt yuv420p -c:v libx264 -threads 4
            -preset ultrafast -tune zerolatency -bf 0 -g {fps * 2} -b:v {bitrate}M
            -maxrate {round(bitrate * 1.23)}M -bufsize {round(bitrate * 2000 / fps)}k""".split()
        if height == size[1]:
            encoder += ["-filter_threads", "3"]
    else:
        # Faster entropy decoding and smaller independent slices keep
        # software clients inside an 8 ms budget on the 1080p120 VM.
        fast = height == 1080 and fps > 60 and pixel_format == "nv12"
        encoder = gamecast.nvenc(fps, pixel_format, size, "h264", bitrate, fast=fast)
        encoder += ["-slices", "8", "-coder", "cavlc"] if fast else ["-slices", "4"]
    encoder += gamecast.scale(size, height)
    encoder += f"-profile:v high -level:v {level} -flush_packets 1 -f avi pipe:1".split()
    return encoder


async def h264_video(ws, fps, pending, size, *, bitrate, software=False, height=None):
    encoder = encoder_args(fps, size, bitrate, software=software, height=height)
    async with gamecast.process(*gamecast.capture_args(fps, size), *encoder) as proc:
        await gamecast.send_frames(ws, fps, pending, access_units(proc.stdout))
