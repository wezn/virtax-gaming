"""Replay a saved playtest on a trusted build without replacing the live source."""

import asyncio
import logging
import secrets
import time
from datetime import UTC, datetime

import aiohttp

from . import cases, ci, history, replay, results
from .admission import Refused
from .game import build_id, milliseconds
from .sizing import InsufficientCapacity

log = logging.getLogger(__name__)


def compatible(pack, meta):
    first = meta["data"]["reports"][0]["fixture"]
    if not pack:
        return first["format"] == cases.SCHEMA
    return (
        bool(pack.replay)
        and first["format"] == replay.FORMAT
        and first["title"] == pack.title
        and first["controls"] == list(pack.controls)
    )


def choices(studio, record):
    """Expose only build IDs. Prefer the current game, then the recorded build."""
    if not studio.source or studio.archived or studio.saved_session or studio.room:
        return []
    current = studio.source.build
    recorded = record["data"]["reports"][0]["fixture"]["game_sha256"]
    builds = studio.games.builds if studio.games else {current: studio.bundle}
    return sorted(
        (key for key, pack in builds.items() if compatible(pack, record)),
        key=lambda key: (key != current, key != recorded),
    )


def stop(studio, body):
    run = studio.check_run
    if not run or studio.busy != "run-tests" or run["status"] != "running" or run["id"] != body.get("id"):
        raise Refused("This test run is no longer active.")
    run["status"] = "stopping"
    studio.notify()


def junit(studio, run_id):
    run = studio.check_run
    if not run or run["id"] != run_id or run["status"] not in ("passed", "failed", "error"):
        raise Refused("Only the latest completed run has a JUnit report.", 404)
    return ci.junit_bytes(run)


async def evaluate(studio, key, case, strict):
    engine = studio.engine
    if studio.games:
        await asyncio.to_thread(studio.games.verified, key)
    elif await asyncio.to_thread(build_id, engine.bundle) != key:
        raise ValueError("Changed build")
    # No room or saved review may open during the run. Only this test can
    # allocate a new copy. If the worker dropped a cleanup reply, retain the
    # exact detached identity for reconciliation without retiring the source.
    guests, points = set(engine.machines), set(engine.points)
    try:
        outcome, error = await ci.evaluate(engine, case, strict_pixels=strict)
        if await asyncio.to_thread(build_id, engine.bundle) != key:
            raise ValueError("Game changed while testing")
        return outcome, error
    finally:
        for name in set(engine.machines) - guests - engine.retired.pending.keys():
            await engine.retired.abandon(name)
        for name in set(engine.points) - points - engine.retired.pending.keys():
            await engine.retired.abandon(name, checkpoint=True)


async def run(studio, body):
    if studio.room or studio.archived or studio.inspection or studio.saved_session or studio.ops.reason:
        raise Refused("Run saved tests from a ready studio between rooms.")
    if (
        body.get("build") != studio.source.build
        or type(body.get("version")) is not int
        or body["version"] != studio.source_version
    ):
        raise Refused("The selected game changed. Review the build before testing.")
    try:
        record = await asyncio.to_thread(results.selection, body.get("id"))
    except (OSError, ValueError) as exc:
        raise Refused("This result set is missing or damaged.", 404) from exc
    key = body.get("candidate", body["build"])
    if key not in choices(studio, record):
        raise Refused("Choose a compatible game with the same title and controls.")
    pack = await asyncio.to_thread(studio.games.verified, key) if studio.games else studio.bundle
    strict = body.get("strict_pixels", False)
    if type(strict) is not bool or (strict and not pack):
        raise Refused("Exact image checks are available for replayable kit games.", 400)
    if studio.engine.hardware:
        try:
            # A Neon Quay comparison also needs a capture and a second guest.
            await studio.engine.check_room(1 if pack else 2, captures=0 if pack else 1)
        except InsufficientCapacity as exc:
            raise Refused("Free more worker capacity before running these tests.", 503) from exc
    fixtures = results.fixtures(record)
    tests = [cases.decode_json(raw) for raw in fixtures]
    prefix = results.NAMES[tests[0]["format"]]
    start = time.monotonic()
    report = studio.check_run = {
        "id": secrets.token_hex(8),
        "engine": studio.engine.label,
        "started": datetime.now(UTC).isoformat(),
        "case_ids": history.case_ids(fixtures),
        "result_id": body["id"],
        "batches": len(record.get("batches", ())) or 1,
        "build": key,
        "recorded": tests[0]["game_sha256"],
        "title": record["data"]["title"],
        "total": len(tests),
        "strict_pixels": strict,
        "status": "running",
        "elapsed_ms": 0,
        "cases": [],
        "passed": 0,
        "failed": 0,
        "errors": 0,
    }
    # Creator commands are serialized. Only fresh test guests read this
    # selection. The source, its undo point, OBS and the lobby stay untouched.
    engine = studio.engine
    original = engine.bundle
    engine.bundle = pack
    try:
        studio.notify()
        for number, case in enumerate(tests, 1):
            if report["status"] == "stopping" or studio.ops.reason:
                break
            tick = time.monotonic()
            item = {"name": f"{prefix}-{number:02d}.json"}
            try:
                value, failure = await evaluate(studio, key, case, strict)
                item.update(status="failed" if failure else "passed", result=value)
                if failure:
                    item["message"] = failure
            except (ValueError, OSError, RuntimeError, aiohttp.ClientError, Refused) as exc:
                log.warning("Studio test %s unavailable (%s)", number, type(exc).__name__)
                item.update(
                    status="error", message="Could not replay this test. Check the build and worker."
                )
            item["elapsed_ms"] = milliseconds(tick)
            report["cases"].append(item)
            report["errors" if item["status"] == "error" else item["status"]] += 1
            report["elapsed_ms"] = milliseconds(start)
            studio.notify()
        if len(report["cases"]) == len(tests):
            report["status"] = "error" if report["errors"] else "failed" if report["failed"] else "passed"
    finally:
        engine.bundle = original
        if report["status"] in ("running", "stopping"):
            report["status"] = "stopped"
            report["reason"] = studio.ops.reason or "Stopped by the creator"
        studio.notify()
    return {"id": report["id"]}
