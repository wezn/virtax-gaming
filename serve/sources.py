"""Make a verified independent game the creator's source without touching the current room."""

import asyncio

from . import library
from .admission import Refused
from .bundle import MAX_SOURCE, MONITOR


def playable(pack, state, commands):
    if state.get("outcome") != "ready":
        return False
    if not pack:
        return len(commands) <= 6 and all(tuple(item) == ("pulse", 0) for item in commands)
    return state.get("tick") == len(commands) <= MAX_SOURCE and all(
        op == "move" and pack.accepts(button, state.get("window_size", MONITOR)) for op, button in commands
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
    if (
        not build
        or saved.meta["format"] not in (library.FORMAT, library.START)
        or bool(pack) != bool(saved.meta["game"])
    ):
        return []
    if pack and (
        list(pack.controls) != saved.meta["game"]["controls"] or pack.title != saved.meta["game"]["title"]
    ):
        return []
    result = []
    for which in library.point_names(saved.meta):
        item = saved.meta[which]
        if item.get("build") == build and playable(pack, item["state"], item["commands"]):
            result.append({"which": which, "tick": item["state"]["tick"], "frame": item["sha"]})
    return result


def start_options(studio):
    """Only the creator sees these preconditions. The current room's start never moves."""
    room = studio.room
    if (
        not studio.engine.hardware
        or studio.archived
        or studio.saved_session
        or studio.inspection
        or not studio.source
        or studio.stage != "ready"
        or (room and not room.active)
    ):
        return []
    game = studio.source
    options = []
    if (
        not game.dead
        and not game.broken
        and game.frame
        and playable(studio.bundle, game.state, game.commands)
    ):
        options.append(
            {
                "which": "source",
                "frame": game.frame.sha,
                "tick": game.state["tick"],
                "version": studio.source_version,
                "room": room.access.id if room else None,
            }
        )
    if room and playable(studio.bundle, room.point.state, room.point.commands):
        options.append(
            {
                "which": "shared",
                "frame": room.point.first.sha,
                "tick": room.point.state["tick"],
                "room": room.access.id,
            }
        )
    return options


async def keep_start(studio, body):
    """Archive the chosen frame without changing the source, undo slot, or a room's journal."""
    which = body.get("which")
    chosen = next((v for v in start_options(studio) if v["which"] == which), None)
    if not chosen or any(type(body.get(k)) is not type(v) or body.get(k) != v for k, v in chosen.items()):
        raise Refused("This start has changed. Choose a playable position again.")
    try:
        label = library.start_label(body.get("label"))
    except ValueError as exc:
        raise Refused(str(exc), 400) from exc
    shared = which == "shared"
    point = studio.room.point if shared else await studio.source.capture()
    try:
        if point.first.sha != chosen["frame"] or point.state["tick"] != chosen["tick"]:
            raise Refused("The captured frame changed. Check the game before saving.")
        return await library.save_start(studio.engine, point, label)
    finally:
        if not shared:
            await studio.engine.retired.abandon(point.name, checkpoint=True)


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
                raise Refused("Only verified saves can become a source.")
            selected = await saved.point(engine, which)
            try:
                await switch(studio, selected)
            finally:
                await engine.retired.abandon(selected.name, checkpoint=True)
    except (ValueError, OSError) as exc:
        raise Refused("Could not verify the saved game. Check the files in Saved runs.", 409) from exc
