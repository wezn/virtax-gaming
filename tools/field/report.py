"""Summarize field records. Reads only the kit's own JSON Lines and prints no raw events."""

import argparse
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path
from statistics import fmean

from clients.native.benchmark import distribution

from .timing import Invalid

VIEWERS = ("native", "chromium")
# Consecutive intervals of one response. Their means add up to the total.
# Percentiles of separate stages do not.
STAGES = ("up", "to_encoder", "encode_to_packet", "send_queue", "down", "packet_to_draw")
CONDITION = (
    "device",
    "network",
    "game",
    "fps",
    "codec",
    "seconds",
    "hits",
    "decoder",
    "stages",
    "credits",
    "simulate",
)
BUILD = ("app", "worker")
PATH = ("decoder", "hardware_decode", "renderer", "pixel_format", "output")
RESAMPLES = 2000
MIN_PAIRS = 4


def load(paths):
    """Return one row per planned session. A planned session with no result is incomplete."""
    sessions = []
    for file, path in enumerate(paths):
        with open(path) as source:
            head, *rows = map(json.loads, source)
        if head.get("schema") != 1 or type(head.get("sessions")) is not int:
            raise Invalid("unknown record")
        jobs, results = {}, {}
        for row in rows:
            target = jobs if "job" in row else results
            if row["session"] in target:
                raise Invalid("repeated session")
            target[row["session"]] = row
        if not results.keys() <= jobs.keys() or len(jobs) > head["sessions"]:
            raise Invalid("unplanned session")
        for number, row in jobs.items():
            result = results.get(number, {"status": "incomplete"})
            sessions.append({"block": (file, row["job"]["pair"]), "job": row["job"], **result})
    return sessions


def p95(values):
    return distribution(values)["p95"]


def totals(session):
    return [event["input_to_draw"] for event in session["events"]]


def interval(blocks, measure, seed=1):
    """Resample whole pairs. Inputs within one session are not independent."""
    if len(blocks) < MIN_PAIRS:
        return None
    rng = random.Random(seed)
    draws = sorted(measure(rng.choices(blocks, k=len(blocks))) for _ in range(RESAMPLES))
    return [round(draws[int(q * (RESAMPLES - 1))], 2) for q in (0.025, 0.975)]


def pooled(blocks, viewer):
    return [value for block in blocks for value in totals(block[viewer])]


def breakdown(events):
    """Mean milliseconds per stage for all responses, and for the slowest twentieth."""
    if not all(stage in event for event in events for stage in STAGES):
        return None
    limit = p95([event["input_to_draw"] for event in events])
    slow = [event for event in events if event["input_to_draw"] >= limit]
    return {
        name: {stage: round(fmean(event[stage] for event in rows), 2) for stage in STAGES}
        for name, rows in (("all", events), ("slowest", slow))
    }


def viewer_report(sessions, blocks, viewer):
    paths = {json.dumps([session.get(key) for key in PATH]) for session in sessions}
    if len(paths) != 1:
        raise Invalid("report each decoder and renderer separately")
    events = [event for session in sessions for event in session["events"]]
    distinct = [session["distinct"] for session in sessions]
    cores = [session["cores"] for session in sessions if session["cores"] is not None]
    return {
        **dict(zip(PATH, json.loads(paths.pop()), strict=True)),
        "sessions": len(sessions),
        "input_to_draw_ms": distribution([event["input_to_draw"] for event in events]),
        "p95_interval_ms": interval(blocks, lambda rows: p95(pooled(rows, viewer))),
        "distinct_fps": None if None in distinct else round(fmean(row["fps"] for row in distinct), 2),
        "long_gaps": sum(session["pacing"]["long_gaps"] for session in sessions),
        "freezes": sum(session["pacing"]["freezes"] for session in sessions),
        "max_gap_ms": max(session["pacing"]["max_gap_ms"] for session in sessions),
        "undrawn": sum(session["received_without_draw"] for session in sessions),
        "missing": sum(session["missing_within_stream"] for session in sessions),
        "video_mbps": round(fmean(session["video_mbps"] for session in sessions), 2),
        "cores": round(fmean(cores), 2) if cores else None,
        "stages_ms": breakdown(events),
    }


def summarize(sessions):
    """Never pool different builds, conditions, decoders, or traced and ordinary runs."""
    groups = defaultdict(list)
    builds = defaultdict(set)
    for session in sessions:
        condition = tuple(session["job"].get(key) for key in CONDITION)
        groups[condition].append(session)
        if session["status"] == "ok":
            builds[condition].add(tuple(session[key] for key in BUILD))
    result = []
    for condition, rows in groups.items():
        if len(builds[condition]) > 1:
            raise Invalid("report each build separately")
        good = [row for row in rows if row["status"] == "ok"]
        pairs = defaultdict(dict)
        for row in good:
            if row["job"]["viewer"] in pairs[row["block"]]:
                raise Invalid("repeated viewer in a pair")
            pairs[row["block"]][row["job"]["viewer"]] = row
        blocks = [pair for pair in pairs.values() if len(pair) == len(VIEWERS)]
        report = {
            "condition": dict(zip(CONDITION, condition, strict=True)),
            "build": dict(zip(BUILD, next(iter(builds[condition]), (None, None)), strict=True)),
            "status": dict(Counter(row["status"] for row in rows)),
            "complete_pairs": len(blocks),
            "viewers": {
                viewer: viewer_report(chosen, blocks, viewer)
                for viewer in VIEWERS
                if (chosen := [row for row in good if row["job"]["viewer"] == viewer])
            },
        }
        if blocks:

            def gain(chosen):
                return p95(pooled(chosen, "chromium")) - p95(pooled(chosen, "native"))

            report["native_p95_gain_ms"] = round(gain(blocks), 2)
            report["native_p95_gain_interval_ms"] = interval(blocks, gain)
        result.append(report)
    return result


def cell(value):
    return "n/a" if value is None else str(value)


def span(value):
    return "n/a" if value is None else f"{value[0]} to {value[1]}"


def markdown(reports):
    lines = [
        "| Game | fps | Traced | Viewer | Sessions | Inputs | Input to draw p50 / p95 / p99 | p95 95% interval"
        " | Distinct fps | Long gaps | Freezes | Cores |",
        "| --- | ---: | --- | --- | ---: | ---: | --- | --- | ---: | ---: | ---: | ---: |",
    ]
    for report in reports:
        job = report["condition"]
        for name, row in report["viewers"].items():
            d = row["input_to_draw_ms"]
            lines.append(
                f"| {job['game']} | {job['fps']} | {'yes' if job['stages'] else 'no'} | {name}"
                f" | {row['sessions']} | {d['n']} | {d['p50']:.1f} / {d['p95']:.1f} / {d['p99']:.1f}"
                f" | {span(row['p95_interval_ms'])} | {cell(row['distinct_fps'])} | {row['long_gaps']}"
                f" | {row['freezes']} | {cell(row['cores'])} |"
            )
    lines += [
        "",
        "| Game | fps | Viewer | Responses | " + " | ".join(STAGES) + " |",
        "| --- | ---: | --- | --- |" + " ---: |" * len(STAGES),
    ]
    for report in reports:
        job = report["condition"]
        for name, row in report["viewers"].items():
            for which, means in (row["stages_ms"] or {}).items():
                lines.append(
                    f"| {job['game']} | {job['fps']} | {name} | {which} | "
                    + " | ".join(f"{means[stage]:.1f}" for stage in STAGES)
                    + " |"
                )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path, nargs="+")
    parser.add_argument("--json", action="store_true", help="Print every aggregate instead of tables")
    args = parser.parse_args(argv)
    try:
        reports = summarize(load(args.records))
    except (Invalid, OSError, ValueError, KeyError, TypeError) as error:
        detail = str(error) if isinstance(error, Invalid) else "unreadable record"
        print(f"Cannot report: {detail}.", file=sys.stderr)
        return 1
    print(json.dumps(reports, indent=2) if args.json else markdown(reports))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
