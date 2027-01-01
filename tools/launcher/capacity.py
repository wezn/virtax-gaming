"""Fixed-workload scoring for the private VM player test. No worker or GPU access."""

import math
from bisect import bisect_right
from dataclasses import asdict, dataclass

from tools.launcher.quality import STREAMS

WINDOW_MS = 20_000
EDGES = 80
MIN_FRACTION = 0.95
MAX_PLAYERS = 4


@dataclass(frozen=True)
class Profile:
    game: str
    height: int
    fps: int
    mbps: int
    p95_ms: int
    codec: str = "av1"
    quality: str = "balanced"

    def settings(self):
        # Updating the launcher's rate ladder must not change a comparison silently.
        if STREAMS[self.height][self.fps][self.quality] != self.mbps:
            raise ValueError("The launcher bitrate changed. Define a new capacity baseline.")
        return {"codec": self.codec, "fps": self.fps, "quality": self.quality}


PROFILES = {
    "range60": Profile("range", 1080, 60, 18, 50),
    "range120": Profile("range", 1080, 120, 30, 40),
    "slipstream60": Profile("slipstream", 720, 60, 8, 50),
    "slipstream120": Profile("slipstream", 720, 120, 14, 40),
}


def percentile(values, fraction=0.95):
    if not values:
        return None
    return sorted(values)[math.ceil(len(values) * fraction) - 1]


def schedule(seat):
    # Stagger the same workload across seats. Neither another player's lamp
    # nor a replay of an earlier edge can acknowledge a missing transition.
    return [75 + 250 * i + (37 * i + 29 * seat) % 70 for i in range(EDGES)]


def score(profile, seat, data):
    """Judge all draws in a fixed wall-clock window, including stalls at either end.

    Frame columns are time, game counter, Space indicator, guest input sequence,
    packet-to-draw ms, decoder queue and coded bytes. No pixels or key text.
    """
    issues = []
    if data["request"] != profile.settings() or not data["native_av1"]:
        issues.append("mode")
    if data["changes"]:
        issues.append("mode change")
    if data["reconnects"]:
        issues.append("reconnect")
    if data["errors"]:
        issues.append("viewer")
    flight = profile.game == "slipstream"
    distinct = repeats = 0
    previous, down = data["before"]
    edges = data["edges"]
    delays, gaps, decode, queue = [], [], [], []
    to_packet, from_packet = [], []
    sent_at = [edge[0] for edge in edges]
    last_response = -1
    expected = schedule(seat)
    if len(edges) != len(expected) or any(
        not due <= at <= due + 50 or bool(i % 2) == pressed
        for i, (due, (at, pressed, _, _)) in enumerate(zip(expected, edges, strict=False))
    ):
        issues.append("input schedule")
    previous_at = size = 0
    invalid = previous is None or down is not False
    unexpected = 0
    for at, serial, lamp, ack, latency, depth, length in data["frames"]:
        if not (previous_at <= at < WINDOW_MS and 0 <= latency <= 5000 and depth >= 0 and length > 0):
            invalid = True
            continue
        decode.append(latency)
        queue.append(depth)
        size += length
        if serial is None or previous is None or type(lamp) is not bool:
            invalid = True
            continue
        # The Range shader has eight counter bits. Slipstream's HUD is
        # attached after matching the game serial to the exact scanout.
        advance = serial - previous if flight else (serial - previous) % 256
        if not advance:
            repeats += 1
            if down != lamp:
                invalid = True
            continue
        if advance < 0 or (not flight and advance >= 128):
            invalid = True
            continue
        distinct += 1
        gaps.append(at - previous_at)
        previous_at, previous = at, serial
        if down != lamp:
            down = lamp
            # A packet already waiting in the decoder cannot acknowledge
            # a later dispatch. If one response is missing, do not pair all
            # subsequent pictures with the wrong control.
            received = at - latency
            index = bisect_right(sent_at, received) - 1
            if index > last_response:
                sent, pressed, sequence, _ = edges[index]
                if pressed == down and (not flight or (sequence and sequence == ack)):
                    last_response = index
                    delays.append(at - sent)
                    to_packet.append(received - sent)
                    from_packet.append(latency)
                    continue
            unexpected += 1
    gaps.append(WINDOW_MS - previous_at)
    if invalid:
        issues.append("frame evidence")
    if unexpected or len(delays) != EDGES:
        issues.append("input response")
    fps = distinct * 1000 / WINDOW_MS
    if fps < profile.fps * MIN_FRACTION:
        issues.append("distinct fps")
    p95 = percentile(delays)
    if p95 is not None and p95 > profile.p95_ms:
        issues.append("input p95")
    return {
        "seat": seat,
        "distinct_fps": fps,
        "draws": len(data["frames"]),
        "repeats": repeats,
        "gap_max_ms": round(max(gaps), 2),
        "responses": len(delays),
        "unexpected": unexpected,
        "input_p95_ms": round(p95, 2) if p95 is not None else None,
        "input_max_ms": round(max(delays), 2) if delays else None,
        "input_to_packet_p95_ms": round(percentile(to_packet), 2) if to_packet else None,
        "response_decode_draw_p95_ms": round(percentile(from_packet), 2) if from_packet else None,
        "queued_input_bytes_max": max((e[3] for e in edges), default=0),
        "decode_draw_p95_ms": round(percentile(decode), 2) if decode else None,
        "decode_queue_max": max(queue, default=0),
        "video_mbps": round(size * 8 / (WINDOW_MS * 1000), 2),
        "changes": data["changes"],
        "reconnects": data["reconnects"],
        "failures": issues,
    }


def cohort(profile, players):
    """All seats must pass individually. Never pool inputs across players."""
    if not 1 <= len(players) <= MAX_PLAYERS or sorted(p["seat"] for p in players) != list(
        range(len(players))
    ):
        raise ValueError("Expected one result per independent seat")
    p95 = [p["input_p95_ms"] for p in players]
    return {
        "profile": asdict(profile),
        "requested": len(players),
        "players": players,
        "minimum_fps": min(p["distinct_fps"] for p in players),
        "worst_p95_ms": None if None in p95 else max(p95),
        "passed": all(not p["failures"] for p in players),
    }


def simulate(profile, seat=0):
    """Deterministic synthetic decoder and game. No timing or capacity claims."""
    flight = profile.game == "slipstream"
    edges = [[at, not i % 2, i + 1, 0] for i, at in enumerate(schedule(seat))]
    frames = []
    index = 0
    for i in range(profile.fps * WINDOW_MS // 1000):
        at = (i + 0.5) * 1000 / profile.fps
        if index < len(edges) and edges[index][0] + 18 <= at:
            index += 1
        serial = round(at) if flight else (i + 1) % 256
        frames.append([at, serial, bool(index % 2), index, 3, 0, 10000])
    return {
        "before": [0, False],
        "frames": frames,
        "edges": edges,
        "request": profile.settings(),
        "native_av1": True,
        "changes": 0,
        "reconnects": 0,
        "errors": 0,
    }


def curve(profile, runs):
    """Summarize one matched hardware series. Each repetition must be independent."""
    attempts = {}
    identities = set()
    build = None
    for run in runs:
        if run["source"] != "hardware" or run["profile"] != asdict(profile):
            raise ValueError("Use matched hardware reports for a single profile")
        if run["trial"] in identities:
            raise ValueError("A repeated report is not another trial")
        identities.add(run["trial"])
        count = run["requested"]
        if count not in range(1, MAX_PLAYERS + 1):
            raise ValueError("Invalid cohort size")
        if "stopped" not in run:
            if not run.get("build") or (build is not None and run["build"] != build):
                raise ValueError("Keep each build and viewer combination separate")
            build = run["build"]
            summary = cohort(profile, run["players"])
            if any(
                run[key] != summary[key] for key in ("requested", "minimum_fps", "worst_p95_ms", "passed")
            ):
                raise ValueError("Inconsistent player evidence")
        attempts.setdefault(count, []).append(run)

    highest = None
    rows = []
    for count, group in sorted(attempts.items()):
        completed = [run for run in group if "stopped" not in run]
        passed = sum(run["passed"] for run in completed)
        # No interpolation across a gap or a failed run. Safety stops are
        # never quality passes. A later pair of fresh trials can measure it.
        if count == (highest or 0) + 1 and passed >= 2 and passed == len(completed):
            highest = count
        p95 = [run["worst_p95_ms"] for run in completed]
        rows.append(
            {
                "players": count,
                "completed": len(completed),
                "passed": passed,
                "stopped": len(group) - len(completed),
                "minimum_fps": min((r["minimum_fps"] for r in completed), default=None),
                "worst_p95_ms": None if None in p95 else max(p95, default=None),
                "failures": sorted({f for r in completed for p in r["players"] for f in p["failures"]}),
            }
        )
    return {"profile": asdict(profile), "highest_repeatable": highest, "curve": rows}
