"""Matched loopback replays for the experimental Linux viewer and Chromium."""

import argparse
import asyncio
import hashlib
import itertools
import json
import math
import os
import platform
import signal
import struct
import subprocess
import sys
import time
from contextlib import asynccontextmanager, suppress
from functools import partial
from pathlib import Path
from unittest.mock import patch

from tools.launcher import capacity_host as host
from tools.launcher import library_fixture, server
from tools.launcher.quality import STREAMS
from tools.launcher.standby import Game

from .fixtures import pattern, video
from .login import private_process
from .protocol import Mode


class Invalid(RuntimeError):
    """Safe, fixed text only. The child handles private URLs."""


def distribution(values):
    if not values:
        return None
    ordered = sorted(values)
    if any(not math.isfinite(x) for x in ordered):
        raise Invalid("Non-finite measurement")
    return {
        "n": len(values),
        **{f"p{p}": round(ordered[math.ceil(len(ordered) * p / 100) - 1], 3) for p in (50, 95, 99)},
    }


def score(record, config):
    if (
        record["changes"]
        or record["sockets"] != 1
        or record["height"] != config["height"]
        or record["width"] != config["height"] * 16 // 9
        or record["codec"].split("-")[0] != config["codec"].split("-")[0]
    ):
        raise Invalid("Mode change, reconnect or mismatched video")
    all_frames = record["frames"]
    if config["replay"]:
        if record["pictures"] != config["frames"] or any(
            not 1 <= r["id"] <= config["frames"] for r in all_frames
        ):
            raise Invalid("Incomplete replay transport")
        # Score the same source IDs even if the decoder misses a picture.
        rows = [r for r in all_frames if r["id"] > config["fps"]]
        expected = config["frames"] - config["fps"]
    else:
        rows = all_frames[record["begin"] : record["end"]]
        expected = rows[-1]["id"] - rows[0]["id"] + 1 if rows else 0
    if len(rows) < 2 or len(record["inputs"]) != config["samples"]:
        raise Invalid("Incomplete sample")
    intervals = [b["draw"] - a["draw"] for a, b in itertools.pairwise(rows)]
    if any(b["id"] <= a["id"] for a, b in itertools.pairwise(rows)) or min(intervals) < 0:
        raise Invalid("Frames were reordered")
    packets = [r["draw"] - r["received"] for r in rows]
    if min(packets) < 0 or sum(intervals) <= 0 or any(ms <= 0 for ms in record["inputs"]):
        raise Invalid("Invalid clock interval")
    elapsed = sum(intervals)
    samples = {"packet_ms": packets, "interval_ms": intervals, "input_ms": record["inputs"]}
    if "done" in rows[0]:
        samples["packet_to_done_ms"] = [r["done"] - r["received"] for r in rows]
    if config["client"] == "native":
        for name in ("packet", "decode", "download", "upload", "draw", "present"):
            samples[name + "_call_ms"] = [r[name + "_us"] / 1000 for r in rows]
    else:
        samples["decode_queue"] = [r["queued"] for r in rows]
        samples["submit_to_output_ms"] = [r["decoded"] - r["submit"] for r in rows]
        samples["draw_call_ms"] = [r["draw"] - r["decoded"] for r in rows]
    if count := config.get("hits"):
        hits = record["hits"]
        if len(hits) != count or any(r["draw"] <= r["at"] for r in hits):
            raise Invalid("Incomplete Range hit check")
        audible = [r for r in hits if r["sound"] is not None]
        if any(r["sound"] < r["at"] for r in audible):
            raise Invalid("Sound preceded its trigger")
        samples["click_to_score_ms"] = [r["draw"] - r["at"] for r in hits]
        samples["click_to_sound_ms"] = [r["sound"] - r["at"] for r in audible]
        samples["sound_minus_score_ms"] = [r["sound"] - r["draw"] for r in audible]
    audio = record["audio"]
    samples["audio_queue_ms"] = [
        s["queued"] for s in audio if rows[0]["draw"] <= s["start"] <= rows[-1]["draw"]
    ]
    if config["replay"]:
        if record["audioPackets"] != config["frames"] * 100 // config["fps"]:
            raise Invalid("Incomplete audio replay")
        # Every half second the sender releases an impulse and a picture
        # at the same source time. Neither endpoint includes device latency.
        by_id = {row["id"]: row["draw"] for row in rows}
        sync = []
        for sample in audio:
            index = sample["index"] - 1
            if index % 50 == 0 and (seq := 1 + index * config["fps"] // 100) in by_id:
                sync.append(sample["start"] - by_id[seq])
        samples["audio_minus_draw_ms"] = sync
    result = {
        "client": config["client"],
        "backend": record["backend"],
        "renderer": record["renderer"],
        "frames": len(rows),
        "fps": round(1000 * (len(rows) - 1) / elapsed, 2),
        "mbps": round(sum(r["bytes"] for r in rows[1:]) * 0.008 / elapsed, 3),
        "missing": expected - len(rows),
        "long_gaps": sum(ms > 1500 / config["fps"] for ms in intervals),
        "queue_max": record["queueMax"],
        "audio_packets": record["audioPackets"],
        "audio_scheduled": len(audio),
        "usage": record["usage"],
        "samples": samples,
    }
    if "chromium" in record:
        result["chromium"] = record["chromium"]
    else:
        result["bytes_per_frame"] = {
            name: rows[0][name] for name in ("converted_bytes", "downloaded_bytes", "uploaded_bytes")
        }
    return result


def summary(runs):
    result = {}
    for client in ("native", "chromium"):
        group = [r for r in runs if r["client"] == client]
        if not group:
            continue
        pooled = {
            key: distribution([v for r in group for v in r["samples"][key]]) for key in group[0]["samples"]
        }
        result[client] = {
            "runs": len(group),
            "frames": sum(r["frames"] for r in group),
            "missing": sum(r["missing"] for r in group),
            "long_gaps": sum(r["long_gaps"] for r in group),
            "queue_max": max(r["queue_max"] for r in group),
            "audio_packets": sum(r["audio_packets"] for r in group),
            "audio_scheduled": sum(r["audio_scheduled"] for r in group),
            **{k: distribution([r[k] for r in group]) for k in ("fps", "mbps")},
            **{
                k: distribution([r["usage"][k] for r in group])
                for k in ("cores", "pss_mib", "gpu_pct", "decoder_pct", "watts")
                if all(r["usage"].get(k) is not None for r in group)
            },
            **{key: value for key, value in pooled.items() if value},
        }
    return result


async def watch(samples):
    """Whole-GPU counters from outside the measured processes."""
    while True:
        at = time.perf_counter()
        metrics, _ = await asyncio.to_thread(host.gpu_sample)
        samples.append((at, metrics))
        await asyncio.sleep(0.25)


def average(samples, usage):
    start = usage["at"]
    rows = [m for at, m in samples if start <= at < start + usage["seconds"]]
    for key in ("gpu_pct", "decoder_pct", "watts") if rows else ():
        if all(row.get(key) is not None for row in rows):
            usage[key] = round(sum(row[key] for row in rows) / len(rows), 2)


async def worker(config, **private):
    if not config.get("gpu"):
        return await client(config, **private)
    samples = []
    task = asyncio.create_task(watch(samples))
    try:
        record = await client(config, **private)
        if task.done():
            task.result()
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
    if "usage" in record:
        average(samples, record["usage"])
    return record


async def client(config, **private):
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "clients.native.bench_client",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        async with asyncio.timeout(75):
            raw, _ = await process.communicate(json.dumps({"config": config, **private}).encode())
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(process.wait(), 5)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                await process.wait()
    if process.returncode:
        kind = json.loads(raw).get("error") if raw else "exited"
        raise Invalid(f"Viewer test failed ({kind})")
    return json.loads(raw)


def timeline(mode, packets):
    # One ordered byte sequence for both viewers. The sound is a diagnostic
    # pulse with a quiet non-zero floor to keep Web Audio scheduling active.
    events = [(i / mode.fps, p) for i, p in enumerate(packets)]
    for i in range(len(packets) * 100 // mode.fps):
        sample = 16384 if i % 50 == 0 else 32
        pcm = struct.pack("<hh", sample, sample) + struct.pack("<hh", 32, 32) * 479
        events.append((i / 100, b"\x02\0" + pcm))
    return sorted(events, key=lambda row: row[0])


async def replay(config, events):
    connections = []

    async def bridge(ws, sid, settings, *, vm_socket):
        connections.append(settings)

        async def send():
            start = time.monotonic()
            for at, payload in events:
                await asyncio.sleep(max(0, start + at - time.monotonic()))
                await ws.send_bytes(payload)

        task = asyncio.create_task(send())
        try:
            async for _ in ws:
                pass
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError, ConnectionError):
                await task

    async with library_fixture.studio("normal", b"") as (fixture, link):
        fixture.machines["range"].spec = Game("Replay", config["height"])
        with patch.object(server, "bridge", bridge):
            record = await worker(config, bookmark=link)
    validate(connections, config)
    return record


def rgb(y, u, v):
    """Limited-range BT.709 YUV, with no display-specific color correction."""
    luma = (y - 16) * 255 / 219
    cb, cr = (u - 128) * 255 / 224, (v - 128) * 255 / 224
    return [
        max(0, min(255, round(c)))
        for c in (luma + 1.5748 * cr, luma - 0.187324 * cb - 0.468124 * cr, luma + 1.8556 * cb)
    ]


def reference(mode, frames):
    # Calculate the RGB reference independently of both viewers. Sample
    # the same positions in the uncompressed synthetic 4:2:0 planes.
    predicate = "+".join(f"eq(n\\,{number - 1})" for number in frames)
    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            pattern(mode),
            "-frames:v",
            str(len(frames)),
            "-filter_threads",
            "1",
            "-vf",
            "select=" + predicate,
            "-fps_mode",
            "passthrough",
            "-pix_fmt",
            "yuv420p",
            "-f",
            "rawvideo",
            "pipe:1",
        ],
        timeout=15,
    )
    plane = mode.width * mode.height
    stride = plane * 3 // 2
    if len(raw) != stride * len(frames):
        raise Invalid("Incomplete reference")
    result = []
    for offset in range(0, len(raw), stride):
        for y in range(4, mode.height, 8):
            for x in range(4, mode.width, 8):
                i = offset + plane + y // 2 * (mode.width // 2) + x // 2
                result.extend(rgb(raw[offset + y * mode.width + x], raw[i], raw[i + plane // 4]))
    return result


def errors(actual, expected):
    if len(actual) != len(expected) or not actual:
        raise Invalid("Incomplete fidelity samples")
    delta = [abs(x - y) for x, y in zip(actual, expected, strict=True)]
    mse = sum(error * error for error in delta) / len(delta)
    return {
        "pixels": len(delta) // 3,
        "absolute_mean": round(sum(delta) / len(delta), 3),
        "absolute_p99": distribution(delta)["p99"],
        "absolute_max": max(delta),
        "psnr_db": round(10 * math.log10(255**2 / mse), 2) if mse else "identical",
    }


async def fidelity(mode, config, events):
    picks = [1, mode.fps // 2, mode.fps]
    source = await asyncio.to_thread(reference, mode, picks)
    first_second = [(at, p) for at, p in events if at < 1 and p[0] == 1]
    images = {}
    for client in ("native", "chromium"):
        record = await replay({**config, "client": client, "colors": picks}, first_second)
        images[client] = record["colors"]
    return {
        **{k: errors(v, source) for k, v in images.items()},
        "between": errors(images["native"], images["chromium"]),
    }


def validate(connections, config):
    if len(connections) != 1:
        raise Invalid("Expected exactly one authenticated playback")
    settings = connections[0]
    if settings != {"codec": config["codec"], "quality": "balanced", "fps": config["fps"]}:
        raise Invalid("Server did not select the requested mode")


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codec", choices=("av1-10", "av1", "h264"), default="av1")
    parser.add_argument("--gpu", action="store_true", help="Decode and draw on an idle GB10's GPU")
    parser.add_argument(
        "--finish", action="store_true", help="Also time each picture's completion on the GPU"
    )
    parser.add_argument("--lock", type=Path, help="Existing hardware coordination file, for --gpu")
    parser.add_argument(
        "--wait", type=int, default=0, help="Seconds to wait for the lock before each round"
    )
    parser.add_argument("--fps", type=int, choices=(60, 120), default=60)
    parser.add_argument("--height", type=int, choices=(720, 1080), default=720)
    parser.add_argument("--seconds", type=int, default=4)
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not 1 <= args.rounds <= 10 or not 2 <= args.seconds <= 10:
        parser.error("Use 1 to 10 rounds of 2 to 10 measured seconds")
    if args.gpu != bool(args.lock) or args.finish > args.gpu or not 0 <= args.wait <= 900:
        parser.error("Use --gpu with --lock, a wait of 0 to 900 seconds and --finish only with both")
    return args


@asynccontextmanager
async def turn(args):
    """Hold the hardware for one short round. Software replays need no lock."""
    if not args.gpu:
        yield lambda work: work()
        return
    from .trial import hardware, supervise

    async with hardware(args.lock, wait=args.wait):
        yield lambda work: supervise(None, work)


async def run(args, output):
    codec = "h264-52" if args.codec == "h264" else args.codec
    mode = Mode(codec, args.height, args.fps, "balanced")
    config = dict(
        codec=codec,
        height=mode.height,
        fps=mode.fps,
        game="range",
        decoder="cuda" if args.gpu else "cpu",
        gpu=args.gpu,
        finish=args.finish,
        samples=0,
        frames=(args.seconds + 1) * mode.fps,
        replay=True,
        colors=False,
    )
    target = STREAMS[mode.height][mode.fps]["balanced"]
    packets = await video(mode, config["frames"], mbps=target)
    events = timeline(mode, packets)
    report = {
        "architecture": platform.machine(),
        "config": config,
        "target_mbps": target,
        "runs": [],
        "replay_sha256": hashlib.sha256(b"".join(data for _, data in events)).hexdigest(),
    }
    async with turn(args) as supervised:
        report["fidelity"] = await supervised(lambda: fidelity(mode, config, events))
    for order in range(args.rounds):
        async with turn(args) as supervised:
            for client in ("native", "chromium") if order % 2 == 0 else ("chromium", "native"):
                job = {**config, "client": client}
                row = score(await supervised(partial(replay, job, events)), job)
                report["runs"].append(row)
                report["summary"] = summary(report["runs"])
                output.seek(0)
                json.dump(report, output, allow_nan=False)
                output.truncate()
                output.flush()
                print("replay", order + 1, client, row["frames"], "frames", row["fps"], "fps", flush=True)
    print(json.dumps(report["summary"], indent=2))


def main():
    private_process()
    args = arguments()
    try:
        with args.out.open("x") as output:
            asyncio.run(run(args, output))
    except (host.Refused, Invalid) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
