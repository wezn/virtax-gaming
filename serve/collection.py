"""Per-room consent to retain small test records before retiring playable returns."""

import asyncio
import logging
import time
from dataclasses import dataclass

from . import results
from .admission import Refused
from .library import StorageFull
from .storage import InUse

log = logging.getLogger(__name__)
RETRY_SECONDS = 30


@dataclass
class Collection:
    enabled: bool = False
    revision: int = 0
    batches: int = 0
    collected: int = 0
    retry_at: float = 0
    holding: bool = False
    final_recorded: bool = False

    def view(self):
        return {
            "enabled": self.enabled,
            "revision": self.revision,
            "batches": self.batches,
            "collected": self.collected,
            "failed": bool(self.retry_at),
            "holding": self.holding,
        }

    def due(self):
        return time.monotonic() >= self.retry_at

    def saved(self, count):
        self.batches += 1
        self.collected += count
        self.retry_at = 0

    def failed(self, studio):
        if not self.retry_at:
            studio.ops.event("result save failed")
        self.retry_at = time.monotonic() + RETRY_SECONDS
        studio.notify()


def selection(room):
    return {"room": room.access.id, "reports": list(reversed(room.reports))}


async def configure(room, body):
    if not room or not room.active or body.get("room") != room.access.id:
        raise Refused("Choose the current playtest.")
    setting = room.collection
    enabled = body.get("enabled")
    if type(enabled) is not bool:
        raise Refused("Choose whether to save results automatically.", 400)
    if type(body.get("revision")) is not int or body["revision"] != setting.revision:
        raise Refused("The collection setting changed. Review it again.")
    if enabled == setting.enabled:
        return
    # A recovery must never resume destructive collection based on a
    # partially saved preference. Publish only after the journal commits.
    async with room.return_lock:
        if not room.active:
            raise Refused("The room has ended.")
        if room.studio.journal:
            try:
                await room.studio.journal.write(room, room.reports.values(), auto_collect=enabled)
            except (OSError, ValueError) as exc:
                raise Refused("Cannot update recovery storage. Check the host.", 503) from exc
        setting.enabled = enabled
        setting.revision += 1
        setting.retry_at = 0
    room.notify()


async def persist(data):
    try:
        return await asyncio.to_thread(results.save_verified, data)
    except (StorageFull, InUse):
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        raise Refused("Could not verify saved results. The returns have not been cleared.", 503) from exc


async def protect_expired(studio, room):
    """Write the terminal state before saving so a crash cannot reopen this room."""
    if not studio.journal or room.collection.final_recorded or room.active:
        return
    try:
        await studio.journal.write(room, room.reports.values(), final=True)
        room.collection.final_recorded = True
    except (OSError, ValueError):
        # The prior protected points are still usable. Results storage can be
        # healthy even when the worker lease directory is out of space.
        studio.ops.event("final recovery write failed")
        log.error("Could not mark the expired room. A restart may recover it with joins paused.")


async def hold(studio, room):
    """After expiry, release player resources but keep the unsaved reports protected."""
    if room.collection.holding:
        return
    room.collection.holding = True
    room.hide_card()
    room.access.listing = None
    studio.focus = studio.presenting = ""
    inspection, studio.inspection = studio.inspection, None
    room.players.clear()
    room.waiting.clear()
    studio.notify()
    if inspection:
        await inspection.retire()
    for seat in room.seats:
        async with seat.lock:
            seat.player = None
            await seat.game.retire()
    room.seats.clear()
    studio.notify()


async def before_end(studio, body):
    """Serialize the last save with handback publication. 'end' blocks new submissions."""
    room = studio.room
    if not room or room.closed:
        return
    setting = room.collection
    save = body.get("save", False)
    if type(save) is not bool:
        raise Refused("Choose whether to save the results.", 400)
    discard = "discard" in body
    if discard and (not setting.holding or body["discard"] != room.access.id):
        raise Refused("Choose the expired playtest before discarding unsaved reports.")
    if save or discard:
        if body.get("room") != room.access.id or "reports" not in body or (save and discard):
            raise Refused("Confirm the current reports before ending the room.")
    if "revision" in body and (type(body["revision"]) is not int or body["revision"] != setting.revision):
        raise Refused("The collection setting changed. Review it again.")
    if "reports" in body and (room.pending or body["reports"] != selection(room)["reports"]):
        raise Refused("Returns changed. Check the latest reports before ending the room.")
    if discard or not (save or setting.enabled or setting.holding):
        return
    if room.pending:
        raise Refused("Wait for incoming submissions before saving and closing.")
    if not room.reports:
        if save:
            raise Refused("No reports to save.")
        return
    try:
        async with room.return_lock:
            data = results.capture(room, selection(room), final=True)
            await protect_expired(studio, room)
            key = await persist(data)
    except (Refused, InUse, StorageFull):
        if setting.enabled or not room.active:
            setting.failed(studio)
        if not room.active:
            if not setting.final_recorded:
                async with room.return_lock:
                    await protect_expired(studio, room)
            await hold(studio, room)
        raise
    setting.saved(len(data["reports"]))
    studio.ops.event("final results saved")
    return {"id": key}


async def when_full(studio, room, limit):
    """Use the same serialized creator command as manual collection."""
    setting = room.collection
    if (
        not setting.enabled
        or not setting.due()
        or len(room.reports) < limit
        or room.pending
        or studio.busy
        or studio.inspection
        or studio.focus
        or not room.active
    ):
        return
    try:
        await studio.command(studio.secret, {"op": "collect-results"} | selection(room))
        studio.ops.event("auto collection")
    except Refused as exc:
        log.warning("Automatic results collection deferred (%s)", exc.status)
        setting.failed(studio)
