"""Laboratory PQ patches through an AV1 encoder and WebCodecs. No desktop or display capture."""

import argparse
import asyncio
import base64
import hashlib
import json
import os
import struct
import subprocess
from pathlib import Path

from playwright.async_api import async_playwright

from tools import gamecast
from tools.launcher import capacity_host
from tools.launcher.desktop_probe import host as lab

SIZE = 2560, 1440
COLOR = "-color_range tv -colorspace bt2020nc -color_trc smpte2084 -color_primaries bt2020".split()
NITS = (0, 0.005, 0.1, 1, 10, 100, 203, 400, 600, 1000)
STEPS = tuple(range(508, 518))
# Linear BT.2020 display component values in cd/m². The first six are
# intentionally outside the gamut of an sRGB canvas.
COLORS = (
    (203, 0, 0),
    (0, 203, 0),
    (0, 0, 203),
    (0, 203, 203),
    (203, 0, 203),
    (203, 203, 0),
    (100, 50, 20),
    (50, 100, 20),
    (20, 50, 100),
    (203, 203, 203),
)
# BT.2020 primaries, D65, hypothetical 0.005 to 1000 cd/m² mastering display.
MASTERING = "G(8500,39850)B(6550,2300)R(35400,14600)WP(15635,16450)L(10000000,50)"


def signal(nits):
    """BT.2100 Table 4 inverse PQ EOTF."""
    y = (nits / 10000) ** (2610 / 16384)
    return ((3424 / 4096 + 2413 / 128 * y) / (1 + 2392 / 128 * y)) ** (2523 / 32)


def pq(nits):
    return round(64 + 876 * signal(nits))


def yuv(rgb):
    """BT.2100 Tables 6 and 9. Convert before quantizing to narrow-range 10-bit."""
    r, g, b = map(signal, rgb)
    y = 0.2627 * r + 0.6780 * g + 0.0593 * b
    return round(64 + 876 * y), round(512 + 896 * (b - y) / 1.8814), round(512 + 896 * (r - y) / 1.4746)


def patches():
    """Neutral luminance, adjacent luma codes, then BT.2020 colour patches."""
    width, height = SIZE

    def word(code):
        return struct.pack("<H", code << 6)

    def row(codes):
        return b"".join(word(code) * (width // len(codes)) for code in codes)

    gray = row([pq(nits) for nits in NITS])
    fine = row(STEPS)
    colours = list(map(yuv, COLORS))
    colour = row([y for y, _, _ in colours])
    chroma = b"".join((word(u) + word(v)) * (width // (2 * len(colours))) for _, u, v in colours)
    band = height // 5
    luma = gray * (2 * band) + fine * (2 * band) + colour * band
    return luma + word(512) * (width * 2 * band) + chroma * (band // 2)


def encode(binary, metadata):
    # Signal synthetic mastering and content light levels only with a build
    # supporting FFmpeg's input metadata options. Never tag an SDR capture.
    tags = ["-mastering_display", MASTERING, "-content_light", "1000,168"] if metadata else []
    command = [
        binary,
        "-nostdin",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "p010le",
        "-s",
        f"{SIZE[0]}x{SIZE[1]}",
        "-framerate",
        "60",
        *COLOR,
        *tags,
        "-i",
        "pipe:0",
        *COLOR,
        *gamecast.av1(60, "p010le", size=SIZE, bitrate=32),
    ]
    return subprocess.run(command, input=patches(), stdout=subprocess.PIPE, timeout=12, check=True).stdout


def check_clip(clip):
    if (
        len(clip) < 44
        or clip[:12] != b"DKIF\x00\x00\x20\x00AV01"
        or struct.unpack_from("<HH", clip, 12) != SIZE
    ):
        raise ValueError("Expected 1440p AV1 in IVF")
    if not 0 < len(clip) - 44 == struct.unpack_from("<I", clip, 32)[0] <= 16 << 20:
        raise ValueError("Expected one complete picture")


def metadata_control(clip):
    """Insert known AV1 metadata only in the generated test picture.

    A separate positive control catches an inspector that is blind to
    metadata. Never count the added OBUs as output from the encoder.
    """
    check_clip(clip)
    # The NVENC fixture emits a temporal delimiter and a short sequence header.
    if len(clip) < 49 or clip[44:47] != b"\x12\0\x0a" or clip[47] > 127:
        raise ValueError("Expected an AV1 sequence header")
    at = 48 + clip[47]
    if at >= len(clip) or (clip[at] >> 3) & 15 not in (3, 6):
        raise ValueError("Expected a frame or frame header after the sequence header")

    # Low-overhead AV1 metadata OBU (type 5), one-byte payload
    # length and type, then a terminating one bit and zero padding.
    def metadata(kind, data):
        return bytes((0x2A, len(data) + 2, kind)) + data + b"\x80"

    cll = metadata(1, struct.pack(">HH", 1000, 168))
    # AV1 stores RGB and D65 xy in 0.16, maximum in 24.8, minimum in 18.14.
    points = (0.708, 0.292, 0.170, 0.797, 0.131, 0.046, 0.3127, 0.3290)
    mdcv = metadata(
        2, struct.pack(">8H2I", *(round(65536 * v) for v in points), 1000 * 256, round(0.005 * 16384))
    )
    payload = clip[44:at] + cll + mdcv + clip[at:]
    return clip[:32] + struct.pack("<I", len(payload)) + clip[36:44] + payload


def inspect(clip):
    check_clip(clip)
    data = json.loads(
        subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-threads",
                "2",
                "-show_frames",
                "-show_streams",
                "-of",
                "json",
                "pipe:0",
            ],
            input=clip,
            stdout=subprocess.PIPE,
            timeout=12,
            check=True,
        ).stdout
    )
    (frame,) = data["frames"]
    if (frame["width"], frame["height"]) != SIZE:
        raise ValueError("Unexpected decoded picture dimensions")
    keys = ("width", "height", "pix_fmt", "color_space", "color_range", "color_primaries", "color_transfer")
    return {
        **{key: frame.get(key) for key in keys},
        "level": data["streams"][0]["level"],
        "frame_metadata": frame.get("side_data_list", []),
        "stream_metadata": data["streams"][0].get("side_data_list", []),
    }


async def browser_probe(packet, level, vulkan):
    flags, env = [], dict(os.environ)
    if vulkan:
        flags = [
            "--enable-gpu",
            "--use-gl=angle",
            "--use-angle=vulkan",
            "--enable-features=Vulkan",
            "--disable-vulkan-surface",
        ]
        env["VK_DRIVER_FILES"] = "/usr/share/vulkan/icd.d/nvidia_icd.json"
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(args=flags, env=env)
        try:
            page = await browser.new_page()
            # Provide a secure loopback origin without making a network request.
            await page.route(
                "**/*", lambda route: route.fulfill(content_type="text/html", body="<canvas></canvas>")
            )
            await page.goto("http://localhost/")
            config = {"codec": f"av01.0.{level:02d}H.10", "codedWidth": SIZE[0], "codedHeight": SIZE[1]}
            result = await page.evaluate(
                (lab.HERE / "hdr.js").read_text(),
                {"config": config, "packet": base64.b64encode(packet).decode("ascii")},
            )
            client = await browser.new_browser_cdp_session()
            gpu = (await client.send("SystemInfo.getInfo"))["gpu"]
            canvas = gpu["featureStatus"]["2d_canvas"]
            if vulkan and (
                canvas != "enabled" or "NVIDIA" not in gpu["auxAttributes"].get("glRenderer", "")
            ):
                raise RuntimeError("Expected an accelerated NVIDIA canvas")
            return {"chromium": browser.version, "canvas": canvas, **result}
        finally:
            await browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, required=True)
    parser.add_argument("--wait", type=int, choices=range(901), default=0, metavar="SECONDS")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    tags = parser.add_mutually_exclusive_group()
    tags.add_argument("--metadata", action="store_true", help="Request static metadata from FFmpeg")
    tags.add_argument(
        "--metadata-control",
        action="store_true",
        help="Insert known metadata after encoding as a separate positive control",
    )
    parser.add_argument("--vulkan", action="store_true")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("Choose a fresh report path")
    try:
        with lab.trial(args.lock, wait=args.wait):
            clip = encode(args.ffmpeg, args.metadata)
            encoded = hashlib.sha256(clip[44:]).hexdigest()
            if args.metadata_control:
                clip = metadata_control(clip)
            stream = inspect(clip)
            client = asyncio.run(lab.bounded(browser_probe(clip[44:], stream["level"], args.vulkan), 20))
    except capacity_host.Refused as exc:
        parser.exit(75, f"Yielding: {exc}\n")
    report = {
        "synthetic": True,
        "physical_display": False,
        "source": {
            "format": "P010",
            "nits": NITS,
            "pq": list(map(pq, NITS)),
            "steps": STEPS,
            "linear_rgb": COLORS,
            "yuv": list(map(yuv, COLORS)),
        },
        "requested_metadata": args.metadata,
        "encoder_packet_sha256": encoded,
        "inspected_packet_sha256": hashlib.sha256(clip[44:]).hexdigest(),
        "inserted_after_encoding": args.metadata_control,
        "stream": stream,
        "browser": client,
    }
    with args.out.open("x") as out:
        os.fchmod(out.fileno(), 0o600)
        json.dump(report, out, indent=2)
        out.write("\n")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
