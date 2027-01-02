"""Join anonymous viewer and sender observations. All monotonic times are in ms."""

import math
from dataclasses import dataclass
from itertools import pairwise

from clients.native.benchmark import distribution


class Invalid(ValueError):
    """Use fixed messages only. Never put peer data in an error."""


def finite(*values):
    if not all(type(v) in (int, float) and math.isfinite(v) for v in values):
        raise Invalid("invalid timing sample")


@dataclass(frozen=True)
class Clock:
    """Bound host minus client time, without assuming equal one-way delays.

    A reply left the host before reaching the viewer. A request left the
    viewer before reaching the host. Widen each interval for quantization
    and an explicit relative drift budget, then intersect the constraints.
    """

    exchanges: list
    ppm: float = 200
    precision_ms: float = 0.2

    def __post_init__(self):
        finite(self.ppm, self.precision_ms)
        if self.ppm < 0 or self.precision_ms < 0 or len(self.exchanges) < 2:
            raise Invalid("incomplete calibration")
        previous = -math.inf
        for tx, arrived, sent, rx in self.exchanges:
            finite(tx, arrived, sent, rx)
            if not previous <= tx <= rx or sent < arrived:
                raise Invalid("unordered calibration")
            previous = rx

    def offset(self, at):
        finite(at)
        if not self.exchanges[0][3] <= at <= self.exchanges[-1][0]:
            raise Invalid("unbracketed client event")
        lo, hi = -math.inf, math.inf
        for tx, arrived, sent, rx in self.exchanges:
            error = self.precision_ms + self.ppm * max(abs(at - tx), abs(at - rx)) / 1e6
            lo = max(lo, sent - rx - error)
            hi = min(hi, arrived - tx + error)
        if hi < lo:
            raise Invalid("inconsistent clock bounds")
        return (lo + hi) / 2, (hi - lo) / 2

    def link(self, client, host, *, upstream):
        finite(host)
        delta, uncertainty = self.offset(client)
        delay = (host - client - delta) * (1 if upstream else -1)
        if delay < -uncertainty:
            raise Invalid("impossible cross-clock order")
        return delay, uncertainty


def pacing(times, start, end, fps):
    """Include both ends of the fixed window, even if the last draw stalls."""
    finite(start, end, fps, *times)
    if start >= end or fps <= 0:
        raise Invalid("invalid playback window")
    gaps = [b - a for a, b in pairwise([start, *times, end])]
    if min(gaps) < 0:
        raise Invalid("unordered draws")
    # A freeze is a gap of at least 50 ms and at least three nominal
    # periods. Only time beyond one expected period counts as frozen.
    period = 1000 / fps
    freezes = [gap for gap in gaps if gap >= max(50, 3 * period)]
    return {
        "fps": round(1000 * len(times) / (end - start), 3),
        "interval_ms": distribution(gaps[1:-1]),
        "long_gaps": sum(g > 1.5 * period for g in gaps),
        "max_gap_ms": round(max(gaps), 3),
        "freezes": len(freezes),
        "frozen_ms": round(sum(gap - period for gap in freezes), 3),
    }


def key(row):
    generation, sequence = row["generation"], row["id"]
    if any(type(i) is not int or i < 1 for i in (generation, sequence)):
        raise Invalid("invalid stream identity")
    return generation, sequence


def index(rows):
    """A healthy handoff can skip sequence numbers. Compare actual packets."""
    result = {}
    for row in rows:
        k = key(row)
        if result and k <= next(reversed(result)):
            raise Invalid("duplicate or reordered packet")
        result[k] = row
    return result


def responses(view, host, clock):
    """Only join Space transitions confirmed on a drawn, responding frame.

    There is at most one outstanding edge in a timing run. The serial here
    is the stream sequence, not the game's counter or an input receipt.
    """
    frames = index(view["frames"])
    sent = index(host["frames"])
    if len(view["edges"]) != len(host["edges"]):
        raise Invalid("input count differs across the link")
    result = []
    previous = -math.inf
    for i, (edge, seen) in enumerate(zip(view["edges"], host["edges"], strict=True)):
        if edge["down"] is not (i % 2 == 0) or edge["down"] is not seen["down"]:
            raise Invalid("ambiguous input pairing")
        at = edge["at"]
        finite(at, seen["at"])
        k = key(edge)
        if k not in frames or k not in sent:
            raise Invalid("missing response frame")
        frame, packet = frames[k], sent[k]
        received, draw = frame["received"], frame["draw"]
        finite(received, draw, packet["sent"])
        if (
            not previous <= at <= received <= draw
            or draw <= at
            or packet["sent"] < seen["at"]
            or frame["down"] is not edge["down"]
            or (seen.get("sequence") and frame.get("ack") != seen["sequence"])
        ):
            raise Invalid("unconfirmed response")
        previous = draw
        if at < view["start"]:
            continue  # Opening press and release.
        if draw > view["end"]:
            raise Invalid("response outside playback window")
        up, up_err = clock.link(at, seen["at"], upstream=True)
        down, down_err = clock.link(received, packet["sent"], upstream=False)
        row = {
            "generation": k[0],
            "id": k[1],
            "at": at - view["start"],
            "input_to_draw": draw - at,
            "up": up,
            "host": packet["sent"] - seen["at"],
            "down": down,
            "packet_to_draw": draw - received,
            "up_bound": up_err,
            "down_bound": down_err,
        }
        if "parsed" in packet:
            parsed = packet["parsed"]
            finite(parsed)
            if not seen["at"] <= parsed <= packet["sent"]:
                raise Invalid("impossible parser order")
            row.update(encoder_index=packet["ordinal"], send_queue=packet["sent"] - parsed)
        if "captured" in packet:
            finite(packet["captured"])
            if not seen["at"] <= packet["captured"] <= packet["parsed"]:
                raise Invalid("impossible capture order")
            row.update(guest_to_scanout=packet["captured"] - seen["at"])
        if "ready" in packet:
            ready = packet["ready"]
            finite(ready)
            if not seen["at"] <= ready <= packet["parsed"]:
                raise Invalid("invalid encoder submission")
            row.update(to_encoder=ready - seen["at"], encode_to_packet=packet["parsed"] - ready)
            if "captured" in packet:
                row.update(scanout_to_encoder=ready - packet["captured"])
            if "encoded" in packet:
                encoded = packet["encoded"]
                finite(encoded)
                if not ready < encoded <= packet["parsed"]:
                    raise Invalid("invalid encoder completion")
                row.update(encode=encoded - ready, mux_to_parser=packet["parsed"] - encoded)
        if "submit" in frame:
            row.update(
                submit=frame["submit"] - received,
                decode=frame["decoded"] - frame["submit"],
                draw=draw - frame["decoded"],
            )
        for name in ("decode", "download", "upload", "draw"):
            if (value := frame.get(name + "_us")) is not None:
                finite(value)
                if value < 0:
                    raise Invalid("negative stage duration")
                row[name] = value / 1000
        if "present" in frame:
            row["present"] = frame["present"] - draw
        result.append({k: round(v, 4) for k, v in row.items()})
    return result


def summarize(view, host, fps):
    """Construct a fixed-schema report. Never return a raw client or VM object."""
    start, end = view["start"], view["end"]
    clock = Clock(view["sync"])
    clock.offset(start)
    clock.offset(end)
    events = responses(view, host, clock)
    packets = index(host["frames"])
    received = index(view["frames"])
    samples = []
    latencies = []
    video_bytes = 0
    skipped = 0
    distinct = []
    last = None
    for k, f in received.items():
        arrival = f["received"]
        finite(arrival)
        if k not in packets:
            raise Invalid("unmatched video packet")
        if start <= arrival < end:
            size = packets[k]["bytes"]
            if type(size) is not int or not 0 < size <= 16 << 20:
                raise Invalid("invalid video payload")
            video_bytes += size
            if f.get("draw") is None:
                skipped += 1
        if f.get("draw") is None:
            continue
        draw = f["draw"]
        finite(draw)
        if "submit" in f:
            finite(f["submit"], f["decoded"])
            if not arrival <= f["submit"] <= f["decoded"] <= draw:
                raise Invalid("invalid decoding order")
        if "present" in f:
            finite(f["present"])
            if f["present"] < draw:
                raise Invalid("invalid presentation order")
        if arrival > draw:
            raise Invalid("draw before receive")
        serial = packets[k].get("serial", f.get("serial"))
        if serial is not None and (type(serial) is not int or serial < 0):
            raise Invalid("invalid picture counter")
        if start <= draw < end:
            samples.append(draw)
            latencies.append(draw - arrival)
            if serial is None or last is None:
                distinct = None
            elif distinct is not None and serial != last:
                distinct.append(draw)
        last = serial
    if not samples or not events:
        raise Invalid("empty timing window")
    values = {
        name + "_ms": distribution([r[name] for r in events if name in r])
        for name in sorted(set().union(*(set(event) for event in events)))
        if name not in {"id", "generation", "at", "encoder_index"}
    }
    hits = view.get("hits", [])
    offsets = []
    for hit in hits:
        finite(hit["at"], hit["draw"])
        if hit["draw"] <= hit["at"]:
            raise Invalid("invalid audio marker")
        if hit["sound"] is not None:
            finite(hit["sound"])
            if hit["sound"] < hit["at"]:
                raise Invalid("early sound")
            offsets.append(hit["sound"] - hit["draw"])
    first, final = next(iter(received)), next(reversed(received))
    return {
        "duration_ms": round(end - start, 3),
        "drawn": len(samples),
        "pacing": pacing(samples, start, end, fps),
        "distinct": None if distinct is None else pacing(distinct, start, end, fps),
        "received_without_draw": skipped,
        "missing_within_stream": sum(k not in received for k in packets if first < k < final),
        "video_mbps": round(video_bytes * 0.008 / (end - start), 3),
        "packet_to_draw_ms": distribution(latencies),
        "hits": len(hits),
        "missed_sounds": len(hits) - len(offsets),
        "click_to_score_ms": distribution([h["draw"] - h["at"] for h in hits]),
        "click_to_sound_ms": distribution([h["sound"] - h["at"] for h in hits if h["sound"] is not None]),
        "sound_minus_score_ms": distribution(offsets),
        "sync": {
            "drift_ppm": clock.ppm,
            "precision_ms": clock.precision_ms,
            "exchanges": len(clock.exchanges),
        },
        "response": values,
        "events": events,
    }
