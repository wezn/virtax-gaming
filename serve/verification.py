"""Exercise a trusted SDK build before giving it to a live audience."""

import asyncio
import contextlib
import re
import time

from . import cases, replay
from .bundle import MAX_PATH, MAX_SOURCE, STATE, move_fields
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
        elif bundle.drag and (
            drag := re.fullmatch(r"([0-9]{1,4})x([0-9]{1,3})-([0-9]{1,4})x([0-9]{1,3})", token)
        ):
            move = tuple(map(int, drag.groups()))
        else:
            raise ValueError("Use comma-separated buttons, taps (120x80) or drags (120x80-240x160)")
        if not bundle.accepts(move) or len(moves) >= (MAX_SOURCE if setup else MAX_PATH):
            raise ValueError("Choose valid game inputs within the move limit")
        moves.append(move)
    return tuple(moves)


async def certify(engine, setup=(), moves=(), *, screens=None, require_change=False):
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
    if screens is not None:
        screens.mkdir(mode=0o700)
        report["screens"] = {}

    def save(name, frame):
        # A region can be a scaled WebP patch or a strip of the camera view.
        # Always export the entire settled monitor with a fixed local name.
        with (screens / name).open("xb") as file:
            file.write(frame.complete.png_patch)

    async def picture(name, frame):
        if screens is not None:
            await asyncio.to_thread(save, name, frame)
            report["screens"][name] = frame.sha

    case = None
    async with contextlib.AsyncExitStack() as scope:
        source = await engine.start()
        scope.push_async_callback(source.close)
        report.update(boot_ms=source.ready_ms, renderer=source.state["renderer"])
        probes = list(enumerate(bundle.controls, 1))
        if bundle.tap:
            w, h = report["window_size"] = source.state["window_size"]
            if not all(bundle.accepts(m, (w, h)) for m in (*setup, *moves)):
                raise ValueError(f"Choose positions inside the {w} by {h} game window")
            positions = [m for m in moves if isinstance(m, (list, tuple))]
            tap = next((m for m in positions if len(m) == 2), (w // 2, h // 2))
            probes.append((tap, "Tap"))
            if bundle.drag:
                drag = next((m for m in positions if len(m) == 4), (w // 4, h // 2, 3 * w // 4, h // 2))
                probes.append((drag, "Drag"))
        for button in setup:
            await replay.move(source, button)
        if source.state["outcome"] != "ready":
            raise ValueError("Choose a setup that leaves the game playable")
        point = await source.capture()
        scope.push_async_callback(engine.discard, point)
        report.update(capture_ms=point.capture_ms, start=point.first.sha)
        await picture("start.png", point.first)
        for i, label in probes:
            # Every probe starts at the same turn, even if the previous button won the game.
            branch = await engine.restore(point)
            try:
                await replay.move(branch, i)
                await picture(f"button-{i}.png" if type(i) is int else f"{label.lower()}.png", branch.frame)
                report["buttons"].append(
                    {
                        **move_fields(i),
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
        changed = any(probe["frame_changed"] for probe in report["buttons"])
        player = await engine.restore(point)
        try:
            for idx, button in enumerate(moves or [value for value, _ in probes], 1):
                if not moves and player.state["outcome"] != "ready":
                    break
                await replay.move(player, button)
                changed |= player.frame.sha != point.first.sha
                await picture(f"move-{idx:02}.png", player.frame)
            handback = await player.capture()
        finally:
            await player.close()
        scope.push_async_callback(engine.discard, handback)
        await picture("returned.png", handback.first)
        report.update(
            visible_change=changed,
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
                await picture("continued.png", takeover.frame)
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
        if not changed and (bundle.window or require_change):
            report["warning"] = (
                "No probe or player move changed the picture. Check the controls, starting position and startup timing."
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
    report.update(passed=changed or not require_change, elapsed_ms=milliseconds(started))
    return report, case
