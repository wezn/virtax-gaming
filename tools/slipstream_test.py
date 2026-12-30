"""Exercise a running Slipstream server from Chromium and measure key-to-canvas latency."""

import argparse
import itertools
import json
import math
from statistics import median

from playwright.sync_api import sync_playwright

from tools import viewer_link
from tools.prove import ensure


def distribution(values):
    values = sorted(values)
    return {"median": round(median(values), 2), "p95": round(values[math.ceil(len(values) * 0.95) - 1], 2)}


def summarize(rows):
    duration = (rows[-1]["now"] - rows[0]["now"]) / 1000
    inputs = [row["elapsed"] for row in rows if row["elapsed"] is not None]
    return {
        "frames": len(rows),
        "seconds": round(duration, 3),
        "canvas_fps": round((len(rows) - 1) / duration, 2),
        "stream_mbps": round(sum(r["bytes"] for r in rows[1:]) * 8e-6 / duration, 2),
        "observed_inputs": len(inputs),
        "key_to_canvas_ms": distribution(inputs),
        **{
            field + "_ms": distribution(r[field] for r in rows) for field in ("capture", "encode", "decode")
        },
    }


def run(port, limited):
    with viewer_link.viewer_link(port, constrained=limited) as (proxy, _), sync_playwright() as playwright:
        args = [f"--host-resolver-rules=MAP 127.0.0.1:{port} 127.0.0.1:{proxy}"] if limited else []
        browser = playwright.chromium.launch(args=args)
        page = browser.new_page()
        page.goto(f"http://127.0.0.1:{port}")
        page.wait_for_function("samples.length>30")
        page.keyboard.press("r", delay=180)
        for i in range(24):
            key = [
                "ArrowRight",
                "ArrowUp",
                "ArrowLeft",
                "ArrowDown",
                "Space",
                "ArrowLeft",
                "ArrowRight",
                "Space",
            ][i % 8]
            page.keyboard.down(key)
            page.wait_for_timeout(240)
            page.keyboard.up(key)
            page.wait_for_timeout(145)
        page.wait_for_function("samples.at(-1).ack===50", timeout=5000)
        rows = page.evaluate("samples.filter(r=>r.ack>0)")
        ensure({1, 2, 4, 8, 16} <= {r["mask"] for r in rows}, "Missing control response")
        ensure(rows[-1]["count"] >= 4 and max(r["speed"] for r in rows) > 125, "Course did not advance")
        ensure(all(b["serial"] > a["serial"] for a, b in itertools.pairwise(rows)), "Repeated frame")
        report = summarize(rows)
        report["sent_inputs"] = 50
        report["chromium"] = browser.version
        if limited:
            report.update(delay_each_way_ms=viewer_link.DELAY_MS, limit_mbps=viewer_link.MBPS)
        browser.close()
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=7910)
    parser.add_argument("--limited", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(args.port, args.limited), indent=2))
