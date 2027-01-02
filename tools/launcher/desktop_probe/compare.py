"""Compare a native encode to its exact generated source and save worst-frame crops."""

import argparse
import hashlib
import json
import math
import os
import shutil
import statistics
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageStat

from tools import gamecast
from tools.launcher import avc, capacity_host
from tools.launcher.desktop_probe import host as lab

YUV = "scale=in_range=pc:out_range=tv:out_color_matrix=bt601:flags=bicubic+accurate_rnd+full_chroma_int"
COLOR = "-colorspace smpte170m -color_range tv -color_primaries bt709 -color_trc iec61966-2-1".split()


def raw(size, fps):
    return ["-f", "rawvideo", "-pix_fmt", "bgr0", "-s", f"{size[0]}x{size[1]}", "-r", str(fps)]


def render(folder, dest, height, fps, markers):
    env = {**os.environ, "__EGL_VENDOR_LIBRARY_FILENAMES": "/usr/share/glvnd/egl_vendor.d/10_nvidia.json"}
    with dest.open("xb") as out:
        subprocess.run(
            [folder / "scene", str(height), str(fps), "raw"],
            cwd=folder,
            env=env,
            input="".join(f"{i} {int(down)}\n" for i, down in markers).encode(),
            stdout=out,
            timeout=30,
            check=True,
        )
    if dest.stat().st_size != len(markers) * height * (height * 16 // 9) * 4:
        raise ValueError("Short raw clip")


def encode(src, dest, args):
    size = args.height * 16 // 9, args.height
    target = (1920, 1080) if args.upscale else size
    if args.codec == "h264":
        command = avc.encoder_args(args.fps, target, args.mbps)
    else:
        command = gamecast.av1(
            args.fps, "bgr0", size=target, bitrate=args.mbps, deep=args.codec == "av1-10"
        )
    down = ["-filter_threads", "3", "-vf", "scale=1920:1080:flags=lanczos"] if args.upscale else []
    with dest.open("xb") as out:
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-re",
                *raw(size, args.fps),
                "-i",
                src,
                *COLOR,
                *down,
                *command,
            ],
            stdout=out,
            timeout=35,
            check=True,
        )
    return inspect(dest, args, target)


def inspect(dest, args, target):
    details = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=codec_name,width,height,pix_fmt,level,color_range,color_space,color_transfer,color_primaries:packet=size",
                "-of",
                "json",
                dest,
            ],
            timeout=20,
        )
    )
    params = details["streams"][0]
    codec = "h264" if args.codec == "h264" else "av1"
    fmt = "yuv420p10le" if args.codec == "av1-10" else "yuv420p"
    if (
        (params["width"], params["height"]) != target
        or len(details["packets"]) != args.frames
        or params["codec_name"] != codec
        or params["pix_fmt"] != fmt
    ):
        raise ValueError("Wrong codec, format, size or frame count")
    return params, round(sum(int(p["size"]) for p in details["packets"]) * 8e-6 * args.fps / args.frames, 2)


def markers_from_strip(data, frames):
    # The source writes 18 black or white blocks across the first 432 pixels.
    width = 18 * 24
    if len(data) != width * 2 * frames:
        raise ValueError("Missing decoder output")
    markers = []
    for offset in range(0, len(data), width * 2):
        samples = data[offset + 12 : offset + width : 24]
        if any(60 < value < 190 for value in samples):
            raise ValueError("Ambiguous frame marker")
        bits = sum(int(value > 128) << i for i, value in enumerate(samples))
        number = bits & 65535
        if not bits & (1 << 17) or (markers and number < markers[-1][0]):
            raise ValueError("Bad frame marker")
        markers.append((number, bool(bits & (1 << 16))))
    return markers


def read_markers(stream, frames):
    strip = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-threads",
            "2",
            "-i",
            stream,
            "-filter_threads",
            "1",
            "-vf",
            "crop=432:2:0:12,format=gray",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "gray",
            "pipe:1",
        ],
        timeout=40,
    )
    return markers_from_strip(strip, frames)


def match(stream, report, args, info):
    first = report["streams"][0]
    if (
        first["fps"] != args.fps
        or first["codec"] != args.codec
        or info["codec_name"] != "av1"
        or report["bitstream"]["pix_fmt"] != info["pix_fmt"]
        or report["target_mbps"] != args.mbps
        or report["requested"]["height"] != args.height
        or len(report["streams"]) != 1
        or len(report["bitstreams"]) != 1
        or report["modes"]
    ):
        raise ValueError("Expected a single uninterrupted native AV1 stream")
    markers = read_markers(stream, args.frames)
    if any(str(i) not in report["renders"] for i, _ in markers):
        raise ValueError("Missing source serial")
    for row in report["frames"]:
        if 1 <= row[1] <= len(markers) and markers[row[1] - 1] != tuple(row[5:7]):
            raise ValueError("Serial differs from the browser")
    return markers


def score(folder, args, size):
    width, height = size
    # Compare at the original native dimensions with identical frame timestamps.
    pts = f"settb=AVTB,setpts=N/({args.fps}*TB)"
    resize = f"scale={width}:{height}:flags=lanczos," if args.upscale else ""
    model = r"version=vmaf_v0.6.1neg\:name=neg"
    graph = (
        f"[0:v]{pts},{resize}format=yuv420p10le[d];[1:v]{pts},{YUV},format=yuv420p10le[r];"
        f"[d][r]libvmaf=model='{model}':feature=name=psnr|name=float_ssim:n_threads=2:log_fmt=json:log_path=frames.json"
    )
    subprocess.run(
        [
            "nice",
            "-n",
            "10",
            args.scorer,
            "-v",
            "error",
            "-nostdin",
            "-threads",
            "2",
            "-i",
            "stream.bin",
            *raw(size, args.fps),
            "-i",
            "source.bin",
            "-filter_complex_threads",
            "2",
            "-filter_complex",
            graph,
            "-f",
            "null",
            "-",
        ],
        cwd=folder,
        check=True,
        timeout=300,
    )
    rows = json.loads((folder / "frames.json").read_text())["frames"]
    if len(rows) != args.frames:
        raise ValueError("VMAF did not compare every frame")
    scores = [r["metrics"] for r in rows]
    worst = min(range(len(rows)), key=lambda i: scores[i]["neg"])
    # VMAF can saturate on the clean canyon, especially after the keyframe.
    motion = min(range(1, len(scores)), key=lambda i: scores[i]["psnr_y"])
    ordered = sorted(r["neg"] for r in scores)
    return scores, {
        **{
            k: round(statistics.mean(s[k] for s in scores), 4)
            for k in ["neg", "psnr_y", "psnr_cb", "psnr_cr", "float_ssim"]
        },
        "p1": round(ordered[math.ceil(0.01 * len(rows)) - 1], 3),
        "worst": round(ordered[0], 3),
        "worst_frame": worst,
        "motion_frame": motion,
        "motion_psnr_y": scores[motion]["psnr_y"],
    }


def regions(size):
    """Native pixel boxes shared by the crop sheet and local error metrics."""
    w, h = size
    for name, title, x, y in [
        ("hud", "Text and shadow ramp", 32, 48),
        ("terrain", "Motion", w // 4, h // 2),
        ("particles", "Particles", w - 540, h // 2 - 128),
        ("shadows", "Cockpit shadows", 0, h - 230),
    ]:
        yield name, title, (x, y, x + 512, y + 216)


def detail(src, decoded):
    # Compare native RGB patches after the same limited-range decode as
    # the crop sheet. Whole-frame scores can hide damage to tiny type.
    def contrast(image):
        lines = image.crop((498, 64, 534, 158)).convert("L")
        columns = lines.resize((lines.width, 1), Image.Resampling.BOX).tobytes()
        return statistics.mean(columns[::2]) - statistics.mean(columns[1::2])

    def rms(region):
        diff = ImageChops.difference(src.crop(region).convert("L"), decoded.crop(region).convert("L"))
        return round(ImageStat.Stat(diff).rms[0], 3)

    return {
        **{name + "_rmse": rms(box) for name, _, box in regions(src.size) if name != "hud"},
        "text_rmse": rms((42, 52, 486, 174)),
        "ramp_rmse": rms((32, 176, 544, 240)),
        "line_contrast_pct": round(100 * contrast(decoded) / contrast(src), 2),
    }


def crops(folder, args, size, number, filename):
    w, h = size
    with (folder / "source.bin").open("rb") as f:
        f.seek(w * h * 4 * number)
        src = Image.frombytes("RGB", size, f.read(w * h * 4), "raw", "BGRX")
    graph = rf"select=eq(n\,{number}),scale={w}:{h}:in_color_matrix=bt601:in_range=tv:out_range=pc:flags=lanczos,format=rgb24"
    data = subprocess.check_output(
        [
            args.scorer,
            "-v",
            "error",
            "-threads",
            "2",
            "-i",
            "stream.bin",
            "-filter_threads",
            "2",
            "-vf",
            graph,
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ],
        cwd=folder,
        timeout=45,
    )
    dec = Image.frombytes("RGB", size, data)
    sheet = Image.new("RGB", (1060, 1080), "#0d131b")
    draw = ImageDraw.Draw(sheet)
    draw.text((12, 10), f"Native source   /   {w} x {h}   /   frame {number}", fill="white")
    draw.text(
        (536, 10),
        f"{'1080p upscaled' if args.upscale else 'Native'}   /   {args.codec}   /   {args.mbps} Mbps",
        fill="white",
    )
    for row, (_, title, box) in enumerate(regions(size)):
        draw.text((12, row * 256 + 38), title, fill="#6cf9dd")
        for col, frame in enumerate((src, dec)):
            sheet.paste(frame.crop(box), (12 + 524 * col, 60 + row * 256))
    sheet.save(args.out / filename)
    return detail(src, dec)


def cli():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--height", type=int, choices=(1080, 1440, 2160), required=True)
    p.add_argument("--fps", type=int, choices=(30, 60, 120), required=True)
    p.add_argument("--mbps", type=int, choices=range(6, 141), metavar="RATE", required=True)
    p.add_argument("--codec", choices=["av1-10", "av1", "h264"], default="av1-10")
    p.add_argument("--upscale", action="store_true")
    p.add_argument("--tempest", action="store_true", help="Use the storm variant of the shader")
    p.add_argument("--lock", type=Path, required=True)
    p.add_argument("--wait", type=int, default=0, choices=range(901), metavar="S")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--frames", type=int, default=120, choices=range(12, 241), metavar="N")
    p.add_argument("--scorer", default="ffmpeg")
    p.add_argument("--clip", type=Path, help="Score an AV1 clip saved with measure, beside its JSON report")
    args = p.parse_args()
    if args.clip and (args.upscale or args.codec == "h264" or args.clip.suffix != ".ivf"):
        p.error("Use a native AV1 .ivf clip and matching .json report")
    if args.upscale and args.height <= 1080:
        p.error("Choose a larger reference than the 1080p comparison")
    if args.out.exists():
        p.error("Choose a fresh result directory")
    size = args.height * 16 // 9, args.height
    with tempfile.TemporaryDirectory(prefix="test-clip-") as tmp:
        folder = Path(tmp)
        src = folder / "source.bin"
        stream = folder / "stream.bin"
        if args.clip:
            report = json.loads(args.clip.with_suffix(".json").read_text())
            args.frames = report["clip_frames"]
            if args.tempest and not report.get("tempest"):
                p.error("Expected a storm clip")
            args.tempest = report.get("tempest", False)
            if not 12 <= args.frames <= 240:
                p.error("Unexpected clip length")
            if args.clip.stat().st_size > 128 << 20:
                p.error("Oversized clip")
            shutil.copyfile(args.clip, stream)
            with stream.open("rb") as data:
                if hashlib.file_digest(data, "sha256").hexdigest() != report["clip_sha256"]:
                    p.error("Clip does not match the report")
            info, mbps = inspect(stream, args, size)
            hz = report["render_hz"]
            markers = match(stream, report, args, info)
        else:
            hz = args.fps
            markers = [(n, False) for n in range(args.frames)]
        try:
            with lab.trial(args.lock, wait=args.wait, tempest=args.tempest) as (scene, _):
                scene_id = lab.scene_id(scene)
                if args.clip and scene_id != report["scene_id"]:
                    p.error("Renderer, shader or HUD changed")
                render(scene, src, args.height, hz, markers)
                if not args.clip:
                    info, mbps = encode(src, stream, args)
        except capacity_host.Refused as exc:
            p.exit(75, f"Yielding: {exc}\n")
        print(info, mbps, flush=True)
        values, summary = score(folder, args, size)
        args.out.mkdir(mode=0o700)
        summary.update(crops(folder, args, size, summary["worst_frame"], "worst.png"))
        motion = crops(folder, args, size, summary["motion_frame"], "motion.png")
        summary.update({"motion_" + k: value for k, value in motion.items()})
        print(summary, flush=True)
        result = {
            "native": size,
            "scene_id": scene_id,
            "tempest": args.tempest,
            "fps": args.fps,
            "render_hz": hz,
            "live": bool(args.clip),
            "markers": markers,
            "unique": len({i for i, _ in markers}),
            "target": args.mbps,
            "payload_mbps_at_target_fps": mbps,
            "measured_video_mbps": report["summary"]["video_mbps"] if args.clip else None,
            "stream": info,
            "upscaled": args.upscale,
            "summary": summary,
            "scores": values,
        }
        (args.out / "metrics.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    cli()
