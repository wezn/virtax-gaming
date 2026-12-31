"""Replay synthetic DOM input through the player and real VM packet writers without a GPU."""

import argparse
import json
import math
import struct
from collections import Counter
from pathlib import Path

from playwright.sync_api import sync_playwright

from tools.launcher.flight_vm import Controls
from tools.venus import GuestControls

PLAYER = Path(__file__).resolve().parents[2] / "examples/launcher"


def replay():
    def route(request):
        name = request.request.url.rsplit("/", 1)[1] or "index.html"
        if name == "launcher.js":
            request.fulfill(body="", content_type="text/javascript")
        elif (PLAYER / name).is_file():
            request.fulfill(path=PLAYER / name)
        else:
            request.abort()

    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--disable-gpu"])
        page = browser.new_page(device_scale_factor=2)
        page.route("**/*", route)
        page.goto("https://trace.invalid/")
        errors = []
        page.on("pageerror", lambda error: errors.append(error.message))
        traces = page.evaluate(Path(__file__).with_suffix(".js").read_text())
        browser.close()
        if errors:
            raise RuntimeError(errors)
        return traces


class Wire:
    def __init__(self):
        self.transport = self
        self.records = []
        self.pending = 0
        self.tick = None

    def write(self, packet):
        self.records.append(packet)

    def get_write_buffer_size(self):
        return self.pending + sum(map(len, self.records))


def check(trace, fps, delay):
    flight = trace["name"].startswith("flight")
    wire = Wire()
    relay = Controls(wire) if flight else GuestControls(wire)
    actual = []
    previous = 0
    duplicates = 0
    for at, *event in trace["packets"]:
        # Drain the simulated writer once per frame, never between packets
        # in the same burst. The relay still enforces its actual byte limit.
        tick = math.ceil((at + delay) * fps / 1000)
        if tick != wire.tick:
            wire.pending = 0
            wire.tick = tick
        relay.event(event)
        if not wire.records and event[0] in ("button", "key"):
            duplicates += 1
        for packet in wire.records:
            wire.pending += len(packet)
            if flight:
                seq, mask = struct.unpack("<II", packet)
                assert seq == event[-1]
                for bit, code in enumerate(["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Space"]):
                    if (mask ^ previous) & (1 << bit):
                        actual.append([at, "key", code, bool(mask & (1 << bit))])
                previous = mask
            else:
                op, x, y = struct.unpack("<iii", packet)
                if op == 3:
                    actual.append([at, "move", x, y])
                elif op == 2:
                    actual.append([at, "button", x - 1, bool(y)])
                elif op == 1:
                    actual.append([at, "key", {32: "Space", 65307: "Escape"}[x], bool(y)])
        wire.records.clear()
    expected = trace["expected"]
    wanted = Counter(map(tuple, expected))
    delivered = Counter(map(tuple, actual))

    def path(events):
        x = y = 0
        shots = []
        for _at, kind, a, b in events:
            if kind == "move":
                x += a
                y += b
            elif kind == "button" and b:
                shots.append([x, y])
        return [x, y], shots

    aim, clicks = path(actual)
    target, shots = path(expected)
    # One simulated clock. Group all delivered events on the first tick
    # at or after arrival, keeping FIFO order within a presentation.
    frames = {}
    for at, *event in actual:
        tick = math.ceil((at + delay) * fps / 1000)
        frames.setdefault(tick, []).append(event)
    return dict(
        name=trace["name"],
        hz=trace["hz"],
        fps=fps,
        delay_ms=delay,
        expected=target,
        delivered=aim,
        clicks=clicks,
        expected_clicks=shots,
        error=[a - b for a, b in zip(aim, target, strict=True)],
        missing=(wanted - delivered).total(),
        extra=(delivered - wanted).total(),
        duplicates=duplicates,
        ordered=actual == expected,
        stuck=len(relay.held),
        frames=frames,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    traces = replay()
    runs = [check(t, fps, delay) for t in traces for fps in (60, 120) for delay in (0, 40)]
    if args.out:
        args.out.write_text(json.dumps({"synthetic": True, "traces": traces, "runs": runs}) + "\n")
    failed = [r for r in runs if not r["ordered"] or r["stuck"] or r["duplicates"]]
    for r in failed:
        if r["fps"] == 60 and not r["delay_ms"]:
            print({k: v for k, v in r.items() if k != "frames"})
    print(f"{len(runs)} synthetic replays, {len(failed)} failures")
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
