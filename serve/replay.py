"""Portable, non-executable tests for games that opt into reproducible variants."""

import re
import time

from . import cases
from .bundle import (
    MAX_PATH,
    MAX_SOURCE,
    REPLAY,
    STATE,
    observation,
    valid_field,
    valid_score,
    variant_args,
)
from .game import milliseconds

FORMAT = "moment.replay/v1"
FIELDS = {
    "format",
    "game_sha256",
    "title",
    "controls",
    "variant",
    "setup",
    "start",
    "steps",
    "observed",
    "pixels",
    "expect",
}


def export(bundle, start, returned):
    if not bundle or bundle.replay != REPLAY:
        raise ValueError("This game does not support portable replay")
    if start.state.get("variant") != returned.state.get("variant"):
        raise ValueError("The game changed its initial variant")
    trace = cases.trace(start, returned)
    data = trace | {
        "format": FORMAT,
        "title": bundle.title,
        "controls": list(bundle.controls),
        "variant": start.state.get("variant"),
        "setup": [value for _, value in start.commands],
        "expect": {key: trace["observed"][key] for key in ("score", "outcome", "field")},
    }
    validate(bundle, data)
    return data


def validate(bundle, data):
    """The file cannot select a program, asset path, environment variable or worker action."""
    if not isinstance(data, dict) or data.get("format") != FORMAT or set(data) != FIELDS:
        raise ValueError(f"Expected a {FORMAT} test. Download a replay test instead of an input trace.")
    if data["title"] != bundle.title or data["controls"] != list(bundle.controls):
        raise ValueError("Choose a trusted build with the same game title and control order")
    if type(data["variant"]) is not int:
        raise ValueError("Invalid start variant")
    variant_args(bundle, data["variant"])
    setup, steps = data["setup"], data["steps"]
    if not isinstance(setup, list) or len(setup) > MAX_SOURCE or not all(map(bundle.accepts, setup)):
        raise ValueError("Invalid creator moves")
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_PATH:
        raise ValueError("Invalid number of player moves")
    for tick, step in enumerate(steps, start=len(setup)):
        if (
            not isinstance(step, dict)
            or set(step) != {"at", "button"}
            or type(step["at"]) is not int
            or step["at"] != tick
            or not bundle.accepts(step["button"])
        ):
            raise ValueError("Expected one valid button at each consecutive turn")
    for name, tick in (("start", len(setup)), ("observed", len(setup) + len(steps))):
        state = data[name]
        if not observation(state, tick) or set(state) != set(STATE):
            raise ValueError("Invalid recorded game state")
    if data["start"]["outcome"] != "ready":
        raise ValueError("Replay must start on a playable turn")
    want = data["expect"]
    if (
        not isinstance(want, dict)
        or not want
        or not want.keys() <= {"score", "outcome", "field"}
        or ("score" in want and not valid_score(want["score"]))
        or ("field" in want and not valid_field(want["field"]))
        or ("outcome" in want and want["outcome"] not in ("ready", "won", "over"))
    ):
        raise ValueError("Expected a score, outcome or game fingerprint assertion")
    pixels = data["pixels"]
    if (
        not isinstance(pixels, dict)
        or set(pixels) != {"start", "observed"}
        or not all(
            isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v)
            for v in [data["game_sha256"], *pixels.values()]
        )
    ):
        raise ValueError("Missing or invalid build or frame hash")


def read(path, bundle):
    data = cases.read_json(path)
    validate(bundle, data)
    return data


async def move(game, button):
    if game.state["outcome"] != "ready":
        raise RuntimeError("Game ended before the next recorded move")
    await game.act("move", button, stream=False)


async def run(engine, case, *, strict_pixels=False):
    """Fresh boot. A changed starting position cannot satisfy an assertion by accident."""
    validate(engine.bundle, case)
    started = time.monotonic()
    game = await engine.start(variant=case["variant"])
    try:
        if game.state.get("variant") != case["variant"]:
            raise RuntimeError("Game ignored the requested variant. Rebuild the SDK runner.")
        for button in case["setup"]:
            await move(game, button)
        for key in STATE:
            if game.state[key] != case["start"][key]:
                raise RuntimeError(f"Starting position drift at {key}. Review the game or fixture.")
        initial = game.frame.sha == case["pixels"]["start"]
        for step in case["steps"]:
            await move(game, step["button"])
        final = game.frame.sha == case["pixels"]["observed"]
        actual = {key: game.state[key] for key in STATE}
        mismatches = [key for key, value in case["expect"].items() if actual[key] != value]
        if strict_pixels:
            if not initial:
                mismatches.append("start_pixels")
            if not final:
                mismatches.append("return_pixels")
        return {
            "engine": engine.label,
            "game": engine.bundle.title,
            "same_build": game.build == case["game_sha256"],
            "setup_moves": len(case["setup"]),
            "tested": len(case["steps"]),
            "observed": actual,
            "expected": case["expect"],
            "initial_frame_equal": initial,
            "frame_equal": final,
            "strict_pixels": strict_pixels,
            "passed": not mismatches,
            "mismatches": mismatches,
            "elapsed_ms": milliseconds(started),
        }
    finally:
        await game.close()
