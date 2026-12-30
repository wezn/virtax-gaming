"""Check a full player turn of large, scrolling updates on a disposable Virtax guest."""

import argparse
import asyncio
import json
import logging
import shutil
import tempfile
from pathlib import Path

from serve import window
from serve.bundle import MAX_PATH
from serve.game import ROOT
from serve.virtax import Virtax
from tools.prove import ensure, save


def long_chart(work):
    chart = shutil.copytree(ROOT / "tools/window_fixtures/scroll", work / "chart")
    page = chart / "index.html"
    original = page.read_text()
    ensure('src="map.js"' in original, "Star Chart entry changed")
    page.write_text(original.replace('src="map.js"', 'src="map.js?long"'))
    parser = argparse.ArgumentParser()
    window.arguments(parser, Path)
    return window.build(
        parser.parse_args([str(chart), str(work / "bundle"), "--startup-ms", "1050", "--step-ms", "1950"])
    )


async def measure(game, button):
    before = game.frame.sha
    await game.act("move", button)
    info = json.loads(await game.engine.renderer(game.name, b"I"))
    ensure(info["checkpointable"], info.get("reason", "Cannot capture this turn"))
    ensure(info["display"]["enabled"] and not info["errors"], "Invalid display after scrolling")
    ensure(game.frame.sha != before and game.timings["frames"] >= 8, "No moving camera")
    ensure(0 < info["journal_bytes"] < info["journal_limit"] // 4, "Excessive retained GPU history")
    print(f"Move {game.state['tick']} · {info['journal_bytes']} journal bytes", flush=True)
    return {
        "button": button,
        "sha": game.frame.sha,
        "frames": game.timings["frames"],
        "journal_bytes": info["journal_bytes"],
        "resources": info["resources"],
        "contexts": info["contexts"],
    }


async def check(bundle):
    async with Virtax(bundle=bundle) as engine:
        source = await engine.start()
        point = await source.capture()
        player = await engine.restore(point)
        # Three circuits, then finish two squares below the original.
        route = (3, 4, 1, 2) * 3 + (3, 4, 1, 4)
        ensure(len(route) == MAX_PATH, "Expected a complete player turn")
        moves = [await measure(player, button) for button in route]
        loop = [m["sha"] for m in moves[:4]]
        ensure(len(set(loop)) == 4 and loop[-1] == point.first.sha, "Wrong camera route")
        ensure([m["sha"] for m in moves[:-1]] == (loop * 4)[:-1], "Repeated landing changed")
        ensure(moves[-1]["sha"] not in loop, "The handback must have its own position")
        back = await player.capture()
        await player.close()
        restored = await engine.restore(back)
        ensure(restored.frame.sha == moves[-1]["sha"], "Wrong camera position on restore")
        next_move = await measure(restored, 2)
        ensure(next_move["sha"] == loop[2], "Takeover did not move up one square")
        await source.act("status")
        ensure(source.frame.sha == point.first.sha and source.state["tick"] == 0, "Source changed")
        return {
            "engine": engine.label,
            "renderer": source.state["renderer"],
            "game_sha256": source.build,
            "start": point.first.sha,
            "moves": moves,
            "handoff": back.first.sha,
            "handoff_gpu_bytes": back.gpu_bytes,
            "continued": next_move,
            "source_unchanged": True,
        }


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / ".build/window-journal.json")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        result = asyncio.run(check(long_chart(Path(folder))))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    save(args.out, result)
    print(f"Verified the return and next move. Saved {args.out}")
