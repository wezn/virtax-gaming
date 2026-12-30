"""Small, non-executable regression fixtures. The VM itself never leaves the host."""

import json
import re
from pathlib import Path

from .game import POWERS, SAME, WORLD, Game, Point, match, power_ok

MAX_CASES = 64

SCHEMA = "neon-quay.gate/v1"
PREDICATE = "locked_gate_blocks_dash"


def fixture(state):
    return {k: state[k] for k in WORLD}


def export(start: Point, attempt: Point):
    if start.build != attempt.build:
        raise ValueError("Mismatched game builds")
    if attempt.commands != (*start.commands, ("dash", attempt.state["power"])):
        raise ValueError("Only a single dash at the shared boundary is supported")
    return {
        "format": SCHEMA,
        "assert": PREDICATE,
        "game_sha256": start.build,
        "start": fixture(start.state),
        "action": {"dash": attempt.state["power"]},
        "observed": fixture(attempt.state),
        "pixels": {"start": start.first.sha, "observed": attempt.first.sha},
    }


def read_json(path: Path):
    if not path.is_file():
        raise ValueError("Expected a regular JSON file")
    with path.open("rb") as source:
        return decode_json(source.read(8193))


def decode_json(raw):
    if len(raw) > 8192:
        raise ValueError("Case exceeds 8 KiB")

    def unique(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError("Duplicate key in test file")
        return result

    try:
        return json.loads(raw, object_pairs_hook=unique)
    except RecursionError as exc:
        raise ValueError("Case is too deeply nested") from exc


def read(path: Path):
    data = read_json(path)
    validate(data)
    return data


def validate(data):
    def require(ok):
        if not ok:
            raise ValueError(f"Expected a {SCHEMA} case")

    require(isinstance(data, dict) and data.get("format") == SCHEMA and data.get("assert") == PREDICATE)
    require(set(data) == {"format", "assert", "game_sha256", "start", "action", "observed", "pixels"})
    require(isinstance(data.get("action"), dict) and set(data["action"]) == {"dash"})
    require(power_ok(data["action"]["dash"]))
    for name in ("start", "observed"):
        state = data.get(name)
        require(isinstance(state, dict) and set(WORLD) == set(state))
        for k in ("actor", "tick", "wind", "power", "pulses"):
            require(type(state[k]) is int and -5 <= state[k] <= 10000)
        require(0 <= state["pulses"] <= 6)
        require(isinstance(state["field"], str) and re.fullmatch("[0-9a-f]{16}", state["field"]))
    require(data["start"]["outcome"] == "ready" and data["start"]["power"] == 0)
    require(
        data["observed"]["outcome"] in ("blocked", "escaped")
        and data["observed"]["power"] == data["action"]["dash"]
    )
    require(isinstance(data.get("pixels"), dict) and set(data["pixels"]) == {"start", "observed"})
    for h in (data.get("game_sha256"), data["pixels"].get("start"), data["pixels"].get("observed")):
        require(isinstance(h, str) and re.fullmatch("[0-9a-f]{64}", h))


def summary(game: Game):
    s = game.state
    return {
        **fixture(s),
        "rule": s["rule"],
        "frame": game.frame.sha,
        "blocked": len(POWERS) - s["leaks"].bit_count(),
        "tested": len(POWERS),
        "passed": s["outcome"] == "blocked" and s["actor"] <= 366,
        "elapsed_ms": game.timings["duration_ms"],
    }


async def play(game: Game, case, *, patched, previous: Point | None = None):
    """Never swap a whole binary under restored RAM. Load just the compatible rule at the boundary."""
    validate(case)
    match(case["start"], game.state, WORLD)
    if patched:
        await game.act("patch")
        match(case["start"], game.state, WORLD)
        if game.state["rule"] != "swept":
            raise RuntimeError("Patch did not load")
    await game.act("dash", case["action"]["dash"])
    if not patched:
        match(case["observed"], game.state, WORLD)
        if previous is not None:
            match(previous.state, game.state, SAME)
            if game.frame.sha != previous.first.sha:
                raise RuntimeError("Reproduced inputs yielded a different frame")
    return summary(game)


async def compare(engine, start: Point, returned: Point, update):
    """Two independent continuations. Don't reuse the first child's state for the fix."""
    case = export(start, returned)
    branches = []
    try:
        for key in ("original", "patched"):
            g = await engine.restore(start)
            branches.append(g)
            update(key, g, None)
            g.changed = lambda g=g, key=key: update(key, g, None)
            result = await play(g, case, patched=key == "patched", previous=returned)
            update(key, g, result)
        return all(g.state["rule"] == rule for g, rule in zip(branches, ("discrete", "swept"), strict=True))
    finally:
        for replica in branches:
            await replica.retire()


async def without_tide(engine, start: Point, power: int, update):
    """Change only the two GL tide textures at the verified start, then run the same dash."""
    game = await engine.restore(start)
    try:
        update("cleared", game, None)
        game.changed = lambda: update("cleared", game, None)
        await game.act("reset-field")
        match(start.state, game.state, ("actor", "tick", "power", "outcome", "pulses", "rule"))
        before = game.state["field"]
        if before == start.state["field"]:
            raise RuntimeError("Reset did not alter the tide texture")
        await game.act("dash", power)
        update("cleared", game, summary(game) | {"start_field": before})
    finally:
        await game.retire()


async def check_case(engine, case: dict, rule: str):
    """CI path from a fresh fixture. It needs no worker ID, secret or snapshot file."""
    validate(case)
    if rule not in ("original", "patched", "compare"):
        raise ValueError("Unknown candidate")
    game = await engine.start()
    point = None
    try:
        for _ in range(case["start"]["pulses"]):
            await game.act("pulse", stream=False)
        match(case["start"], game.state, WORLD)
        point = await game.capture()
        results = {
            "engine": engine.label,
            "initial_frame_equal": game.frame.sha == case["pixels"]["start"],
            "same_build": game.build == case["game_sha256"],
        }
        for k in ("original", "patched"):
            if rule not in ("compare", k):
                continue
            trial = await engine.restore(point)
            try:
                results[k] = await play(trial, case, patched=k == "patched")
                if k == "original":
                    results[k]["frame_equal"] = trial.frame.sha == case["pixels"]["observed"]
            finally:
                await trial.close()
        return results
    finally:
        await game.close()
        if point is not None:
            await engine.discard(point)


def trace(start: Point, attempt: Point):
    """An SDK trace is scoped to its live start. A new process may generate a new world."""
    from .bundle import STATE

    if start.build != attempt.build or attempt.commands[: len(start.commands)] != start.commands:
        raise ValueError("Run did not start at this capture")
    return {
        "format": "moment.inputs/v1",
        "game_sha256": start.build,
        "start": {key: start.state[key] for key in STATE},
        "steps": [
            {
                "at": start.state["tick"] + index,
                **({"button": button} if type(button) is int else {"tap": list(button)}),
            }
            for index, (_, button) in enumerate(attempt.commands[len(start.commands) :])
        ],
        "observed": {key: attempt.state[key] for key in STATE},
        "pixels": {"start": start.first.sha, "observed": attempt.first.sha},
    }


async def follow(engine, start: Point, attempt: Point, update):
    from .bundle import STATE

    route = trace(start, attempt)
    copy = await engine.restore(start)
    try:
        for step in route["steps"]:
            if step["at"] != copy.state["tick"] or copy.state["outcome"] != "ready":
                raise RuntimeError("Cannot issue the next input on the same tick")
            update("original", copy, None)
            copy.changed = lambda: update("original", copy, None)
            await copy.act("move", engine.bundle.read_move(step))
        match(attempt.state, copy.state, STATE)
        if copy.frame.sha != attempt.first.sha:
            raise RuntimeError("The trace ended on a different display")
        update("original", copy, {"frame": copy.frame.sha, "tested": len(route["steps"]), "passed": True})
    finally:
        await copy.retire()
