"""Compare two viewers on a dedicated field client, or smoke-test them offline."""

import argparse
import asyncio
import json
import logging
import os
import re
import sys
from pathlib import Path

from clients.native.login import private_process

from . import device, timing, transport, viewer

NETWORKS = ("ethernet", "wifi-good", "wifi-weak", "internet")
RENDERERS = ("surface", "software", "metal", "opengl", "opengles2", "direct", "canvas", "gpu-canvas")
DECODERS = (
    "cpu",
    "cuda",
    "vaapi",
    "videotoolbox",
    "Dav1dVideoDecoder",
    "FFmpegVideoDecoder",
    "VideoToolboxVideoDecoder",
    "VaapiVideoDecoder",
    "V4L2VideoDecoder",
    "D3D11VideoDecoder",
    "VpxVideoDecoder",
    "unknown",
)


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--inventory", action="store_true", help="Print anonymous local capabilities and exit"
    )
    mode.add_argument(
        "--dry-run", action="store_true", help="Delayed synthetic guest on loopback, software only"
    )
    mode.add_argument("--local-vm", action="store_true", help="Guarded server-side software control")
    mode.add_argument(
        "--remote", action="store_true", help="Approved client SSH route, fullscreen and real audio"
    )
    parser.add_argument("--test-card", action="store_true", help="Check remote path with a simulated guest")
    parser.add_argument("--network", choices=NETWORKS)
    parser.add_argument("--device", type=int, help="Local numeric label for this device and screen")
    parser.add_argument("--game", choices=("range", "slipstream"), default="range")
    parser.add_argument("--codec", choices=("av1", "h264"), default="av1")
    parser.add_argument("--fps", type=int, choices=(60, 120), default=60)
    parser.add_argument("--decoder", choices=("videotoolbox", "cuda", "vaapi", "cpu"))
    parser.add_argument("--viewer", choices=("both", "native", "chromium"), default="both")
    parser.add_argument("--pairs", type=int, default=2)
    parser.add_argument("--seconds", type=int, default=10)
    parser.add_argument(
        "--hits", type=int, default=0, help="Additional Range score and sound checks after play"
    )
    parser.add_argument(
        "--stages",
        action="store_true",
        help="Trace real VM encoder boundaries and guest frame counters in a separate diagnostic block",
    )
    parser.add_argument(
        "--credits",
        type=int,
        choices=(1, 2),
        help="Experiment: Range captures requested ahead of the encoder (normally 2), with --stages",
    )
    parser.add_argument("--lock", type=Path)
    parser.add_argument("--wait", type=int, default=0)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if args.inventory:
        return args
    if args.stages and (args.dry_run or args.test_card):
        parser.error("encoder tracing requires a real VM")
    if args.credits and not (args.stages and args.game == "range"):
        parser.error("--credits requires --stages and Range")
    if not args.out:
        parser.error("give a new --out path")
    if args.remote:
        if not args.network or not args.device or not 1 <= args.device <= 999:
            parser.error("specify --network and a numeric --device from 1 to 999")
        if not args.decoder:
            args.decoder = "videotoolbox" if sys.platform == "darwin" else "auto"
    else:
        if args.test_card or args.network or args.device is not None or args.decoder not in (None, "cpu"):
            parser.error("local controls use only loopback and software")
        args.decoder = "cpu"
    if args.local_vm != bool(args.lock) or (args.wait and not args.local_vm):
        parser.error("only --local-vm requires --lock and accepts --wait")
    if not 0 <= args.wait <= 900 or not 1 <= args.pairs <= 32 or not 2 <= args.seconds <= 600:
        parser.error("use 0-900 seconds wait, 1-32 pairs and 2-600 seconds of play")
    if not 0 <= args.hits <= 32 or (args.hits and args.game != "range"):
        parser.error("use 0-32 hits on Range only")
    return args


def jobs(args):
    for i in range(args.pairs):
        order = ("native", "chromium") if i % 2 == 0 else ("chromium", "native")
        for client in order:
            if args.viewer in (client, "both"):
                yield {
                    "viewer": client,
                    "pair": i + 1,
                    "game": args.game,
                    "fps": args.fps,
                    "seconds": args.seconds,
                    "codec": "av1" if args.codec == "av1" else "h264-52",
                    "hits": args.hits,
                    "stages": args.stages,
                    "credits": args.credits,
                    "simulate": args.dry_run or args.test_card,
                    "headless": not args.remote,
                    "decoder": args.decoder,
                    "network": args.network or "loopback",
                    "device": args.device,
                }


def safe_result(job, view, host):
    if (
        host["simulation"] is not job["simulate"]
        or not host["matched"]
        or host["boot"]
        not in ("simulation", "boot", "restored", "restored-private-boot", "shared-disk", "private-copy")
    ):
        raise timing.Invalid("unverified game")
    if view.get("decoded_size") is not None:
        if len(view["decoded_size"]) != 2:
            raise timing.Invalid("invalid picture size")
        timing.finite(*view["decoded_size"])
    if view.get("pixel_format") not in (None, "I420", "NV12") or type(view.get("vsync", False)) is not bool:
        raise timing.Invalid("unknown pixel format")
    if view["renderer"] not in RENDERERS or view["decoder"] not in DECODERS:
        raise timing.Invalid("unknown output path")
    version = view.get("chrome")
    if version is not None and not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", version):
        raise timing.Invalid("unknown browser build")
    for build in ("app", "worker"):
        if build in host and not re.fullmatch("[0-9a-f]{40}", host[build]):
            raise timing.Invalid("invalid revision")
    if view["hardware_decode"] is not None and type(view["hardware_decode"]) is not bool:
        raise timing.Invalid("invalid verification")
    if len(view["output"]) != 2:
        raise timing.Invalid("invalid display size")
    timing.finite(
        *view["output"], host["changes"], host["connections"], host["target_mbps"], view["audio_packets"]
    )
    for key in ("hz", "cores", "audio_drops"):
        if view.get(key) is not None:
            timing.finite(view[key])
    record = {
        "app": host["app"],
        "worker": host.get("worker"),
        "boot": host["boot"],
        "target_mbps": host["target_mbps"],
        "renderer": view["renderer"],
        "vsync": view.get("vsync"),
        "decoded_size": view.get("decoded_size"),
        "pixel_format": view.get("pixel_format"),
        "decoder": view["decoder"],
        "hardware_decode": view["hardware_decode"],
        "output": view["output"],
        "display_mode_hz" if job["viewer"] == "native" else "animation_hz": view["hz"],
        "version": version,
        "cores": view["cores"],
        "reconnects": host["connections"] - 1,
        "changes": host["changes"],
        "audio_packets": view["audio_packets"],
        "audio_drops": view.get("audio_drops"),
    }
    if (
        not view["format_ok"]
        or view.get("decoded_size") != [1920, 1080]
        or view.get("pixel_format") is None
        or host["changes"]
        or host["connections"] != 1
        or host["generations"] != 1
    ):
        return {**record, "status": "unmatched"}
    if job["stages"]:
        info = host["stages"]
        if info["encoder"] not in ("av1_nvenc", "h264_nvenc", "libx264", "libaom-av1"):
            raise timing.Invalid("unknown encoder")
        record["encoder"] = info["encoder"]
        for name in ("measured", "split", "packets", "held"):
            timing.finite(info[name])
            record["encoder_" + name] = info[name]
        if not info["measured"]:
            return {**record, "status": "untraced"}
    summary = timing.summarize(view, host, job["fps"])
    if len(summary["events"]) != len(viewer.schedule(job["seconds"])) or summary["hits"] != job["hits"]:
        raise timing.Invalid("incomplete playback")
    if job["simulate"] and min(edge["host"] for edge in summary["events"]) < 49:
        raise timing.Invalid("early simulated response")
    return {**record, **summary, "status": "ok"}


async def trial(args, job):
    charge = []

    async def measure(request, private):
        charge.append(device.battery())
        result = await viewer.measure(request, private)
        charge.append(device.battery())
        return result

    try:
        view, host = await transport.session(
            job,
            measure,
            remote=args.remote,
            lock=args.lock,
            wait=args.wait,
        )
        result = safe_result(job, view, host)
        result["battery"] = charge
        return result
    except transport.Failed as failure:
        return {"status": str(failure)}
    except timing.Invalid:
        return {"status": "invalid"}
    except TimeoutError:
        return {"status": "timeout"}
    except Exception:
        # Browser, driver, SSH and application errors may include private URLs.
        return {"status": "viewer"}


def save(output, record):
    output.write(json.dumps(record, allow_nan=False, separators=(",", ":")) + "\n")
    output.flush()
    os.fsync(output.fileno())


async def run(args, output):
    plan = list(jobs(args))
    build = device.build()
    save(output, {"schema": 1, "inventory": device.inventory(), "client": build, "sessions": len(plan)})
    failed = False
    for index, job in enumerate(plan):
        if index and not job["simulate"]:
            await asyncio.sleep(5)  # Leave the host available between turns.
        save(output, {"session": index + 1, "job": job})
        result = await trial(args, job)
        if result["status"] == "ok" and (result["app"] != build["app"] or device.build() != build):
            result["status"] = "unmatched"
        save(output, {"session": index + 1, **result})
        print(
            index + 1,
            job["viewer"],
            result["status"],
            result.get("response", {}).get("input_to_draw_ms", ""),
            flush=True,
        )
        if result["status"] != "ok":
            failed = True
            if result["status"] in ("refused", "connection", "host", "configuration", "cleanup"):
                break
    return int(failed)


def main():
    private_process()
    logging.disable(logging.CRITICAL)
    args = arguments()
    if args.inventory:
        print(json.dumps(device.inventory(), indent=2))
        return 0
    try:
        with args.out.open("x") as output:
            return asyncio.run(run(args, output))
    except (asyncio.CancelledError, KeyboardInterrupt):
        return 130
    except OSError:
        print("Use a fresh writable output file.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
