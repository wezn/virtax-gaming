"""Make a verified independent game the creator's source without touching the current room."""

import asyncio

from . import library
from .admission import Refused
from .bundle import MAX_SOURCE


def playable(pack, state, commands):
    if state.get("outcome") != "ready":
        return False
    if not pack:
        return len(commands) <= 6 and all(tuple(item) == ("pulse", 0) for item in commands)
    return state.get("tick") == len(commands) <= MAX_SOURCE and all(
        op == "move" and pack.accepts(button) for op, button in commands
    )


def available(studio):
    current = studio.inspection
    return bool(
        not studio.archived
        and studio.bundle
        and studio.room
        and studio.room.active
        and current
        and not current.broken
        and not current.dead
        and not studio.source.broken
        and playable(studio.bundle, current.state, current.commands)
    )


def choices(saved, pack, build):
    if not build or saved.meta["format"] != library.FORMAT or bool(pack) != bool(saved.meta["game"]):
        return []
    if pack and (
        list(pack.controls) != saved.meta["game"]["controls"] or pack.title != saved.meta["game"]["title"]
    ):
        return []
    result = []
    for which in ("start", "run"):
        item = saved.meta[which]
        if item.get("build") == build and playable(pack, item["state"], item["commands"]):
            result.append({"which": which, "tick": item["state"]["tick"], "frame": item["sha"]})
    return result


async def switch(studio, point, *, undo=False, close_review=False):
    """All failure-prone preparation precedes publication. The old game remains live on failure."""
    engine = studio.engine
    prior = studio.source
    candidate = await engine.restore(point)
    try:
        if (
            candidate.broken
            or candidate.dead
            or not candidate.frame
            or candidate.frame.sha != point.first.sha
        ):
            raise RuntimeError("The new source did not match the selected game.")
        back = None if undo else await prior.capture()
    except BaseException:
        await candidate.retire()
        raise
    # No await between changing the source, undo slot and broadcast selection.
    old, studio.previous = studio.previous, back
    studio.source = candidate
    studio.source_version += 1
    candidate.changed = studio.notify
    inspection = None
    if close_review:
        inspection, studio.inspection = studio.inspection, None
        studio.focus = studio.presenting = ""
    studio.notify()
    await prior.retire()
    if inspection:
        await inspection.retire()
    if old:
        await engine.retired.abandon(old.name, checkpoint=True)


async def apply(studio, body):
    op = body["op"]
    engine = studio.engine
    room = studio.room
    if (
        studio.archived
        or studio.saved_session
        or type(body.get("version")) is not int
        or body["version"] != studio.source_version
        or body.get("source") != studio.source.frame.sha
        or body.get("room") != (room.access.id if room else None)
    ):
        raise Refused("The source or room changed. Review the current game first.")
    if op == "undo-source":
        if studio.inspection or not studio.previous or body.get("frame") != studio.previous.first.sha:
            raise Refused("The previous source is no longer available.")
        await switch(studio, studio.previous, undo=True)
        return
    if studio.source.broken:
        raise Refused("Restore the source before replacing it.")
    if op == "use-view":
        game = studio.inspection
        if not available(studio) or body.get("id") != studio.focus or body.get("frame") != game.frame.sha:
            raise Refused("Choose a playable takeover within the game's setup limit.")
        report = studio.find(studio.focus)
        # The creator may have taken extra moves since opening the returned game.
        if tuple(game.commands) == report.point.commands and game.frame.sha == report.point.first.sha:
            await switch(studio, report.point, close_review=True)
        else:
            selected = await game.capture()
            try:
                await switch(studio, selected, close_review=True)
            finally:
                await engine.retired.abandon(selected.name, checkpoint=True)
        return
    if op != "use-save" or room or not engine.hardware:
        raise Refused("End the room before using a compatible saved game.")
    try:
        with library.open_saved(body.get("id")) as saved:
            which = body.get("which")
            options = choices(saved, studio.bundle, studio.source.build)
            if not any(o["which"] == which and o["frame"] == body.get("frame") for o in options):
                raise Refused("Choose a playable moment saved with this game build.")
            if not await asyncio.to_thread(saved.verify):
                raise Refused("Only verified archive pairs can become a source.")
            selected = await saved.point(engine, which)
            try:
                await switch(studio, selected)
            finally:
                await engine.retired.abandon(selected.name, checkpoint=True)
    except (ValueError, OSError) as exc:
        raise Refused("Could not verify the saved game. Check the files in Saved runs.", 409) from exc
