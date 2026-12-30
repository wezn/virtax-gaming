"""Exercise a trusted SDK build before giving it to a live audience."""

import asyncio
import contextlib
import re
import time

from . import cases, replay
from .bundle import MAX_PATH, MAX_SOURCE, STATE
from .game import build_id, match, milliseconds


def route(value, bundle, *, setup=False):
    if value is None:
        return ()
    moves = []
    for token in value.split(","):
        if re.fullmatch("[1-6]", token):
            move = int(token)
        elif bundle.tap and re.fullmatch("[0-9]{1,4}x[0-9]{1,3}", token):
            move = tuple(map(int, token.split("x")))
        else:
            raise ValueError("Use comma-separated buttons or window taps such as 120x80")
        if not bundle.accepts(move) or len(moves) >= (MAX_SOURCE if setup else MAX_PATH):
            raise ValueError("Choose valid game inputs within the move limit")
        moves.append(move)
    return tuple(moves)


async def certify(engine, setup=(), moves=()):
    """One source, independent button probes, a handback, takeover and deterministic replay."""
    bundle = engine.bundle
    if not bundle or not bundle.files:
        raise ValueError("Choose a trusted game directory")
    if (
        len(setup) > MAX_SOURCE
        or len(moves) > MAX_PATH
        or not all(bundle.accepts(x) for x in (*setup, *moves))
    ):
        raise ValueError("Invalid test route")
    before = await asyncio.to_thread(build_id, bundle)
    started = time.monotonic()
    report = {
        "format": "moment.certification/v1",
        "title": bundle.title,
        "game_sha256": before,
        "engine": engine.label,
        "buttons": [],
        "setup": list(setup),
    }
    if bundle.window:
        report.update(window=bundle.window, observation="window-pixels")
    case = None
    async with contextlib.AsyncExitStack() as scope:
        source = await engine.start()
        scope.push_async_callback(source.close)
        report.update(boot_ms=source.ready_ms, renderer=source.state["renderer"])
        probes = list(enumerate(bundle.controls, 1))
        if bundle.tap:
            w, h = report["window_size"] = source.state["window_size"]
            if not all(bundle.accepts(m, (w, h)) for m in (*setup, *moves)):
                raise ValueError(f"Choose taps inside the {w} by {h} game window")
            tap = next((m for m in moves if isinstance(m, (list, tuple))), (w // 2, h // 2))
            probes.append((tap, "Tap"))
        for button in setup:
            await replay.move(source, button)
        if source.state["outcome"] != "ready":
            raise ValueError("Choose a setup that leaves the game playable")
        point = await source.capture()
        scope.push_async_callback(engine.discard, point)
        report.update(capture_ms=point.capture_ms, start=point.first.sha)
        for i, label in probes:
            # Every probe starts at the same turn, even if the previous button won the game.
            branch = await engine.restore(point)
            try:
                await replay.move(branch, i)
                report["buttons"].append(
                    {
                        **({"button": i} if type(i) is int else {"tap": i}),
                        "control": label,
                        "restore_ms": branch.ready_ms,
                        "input_ms": branch.timings["duration_ms"],
                        "outcome": branch.state["outcome"],
                        "frame_changed": branch.frame.sha != point.first.sha,
                        **({"sha": branch.frame.sha} if bundle.window else {}),
                    }
                )
            finally:
                await branch.close()
        player = await engine.restore(point)
        try:
            for button in moves or [value for value, _ in probes]:
                if not moves and player.state["outcome"] != "ready":
                    break
                await replay.move(player, button)
            handback = await player.capture()
        finally:
            await player.close()
        scope.push_async_callback(engine.discard, handback)
        report.update(
            return_ms=handback.capture_ms,
            returned=handback.first.sha,
            moves=[button for _, button in handback.commands[len(point.commands) :]],
        )
        takeover = await engine.restore(handback)
        try:
            report["takeover_ms"] = takeover.ready_ms
            report["continued"] = takeover.state["outcome"] == "ready"
            if report["continued"]:
                await replay.move(takeover, probes[0][0])
                if bundle.window:
                    report["continued_sha"] = takeover.frame.sha
        finally:
            await takeover.close()
        await cases.follow(engine, point, handback, lambda *_: None)
        report["snapshot_replay"] = True
        await source.act("status", stream=False)
        match(point.state, source.state, STATE)
        if source.frame.sha != point.first.sha:
            raise RuntimeError("Player inputs changed the source display")
        report["source_unchanged"] = True
        if bundle.window and not any(b["frame_changed"] for b in report["buttons"]):
            report["warning"] = (
                "No individual input changed the opening picture. Check the window, controls and startup timing."
            )
        if bundle.replay:
            case = replay.export(bundle, point, handback)
    if case:
        report["fresh_boot"] = await replay.run(engine, case, strict_pixels=True)
        if not report["fresh_boot"]["passed"]:
            raise RuntimeError(
                "A fresh boot changed the returned state or pixels. Review variant-v1 support."
            )
    if before != await asyncio.to_thread(build_id, bundle):
        raise RuntimeError("The build changed during verification")
    report.update(passed=True, elapsed_ms=milliseconds(started))
    return report, case
