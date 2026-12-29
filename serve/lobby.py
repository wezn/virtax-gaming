"""An opt-in waiting page. Reading it never reserves a seat or reveals a direct invitation."""

import json
import logging
import re

from .admission import Link, Refused, secret_equal, until
from .library import fingerprint
from .storage import atomic_json, regular, sync_dir

log = logging.getLogger(__name__)


class LobbyFile:
    """One optional waiting-page key per studio port, protected by the studio's port lock."""

    def __init__(self, root, port, audience, engine):
        self.path = root / f"lobby-{port}.json"
        self.profile = {"format": "moment.lobby/v1", "port": port, "origin": audience, "engine": engine}
        self.saved = False
        self.inactive = False

    def restore(self):
        # Bind the link to the original viewer origin and backend. Never carry a
        # listing ID, room, entry pass or any other authority into the next boot.
        try:
            if not self.path.exists() and not self.path.is_symlink():
                return None
            if (
                not regular(self.path)
                or self.path.stat().st_mode & 0o077
                or self.path.stat().st_size > 4096
            ):
                raise ValueError("Invalid lobby file")
            value = json.loads(self.path.read_bytes())
            if (
                not isinstance(value, dict)
                or value.get("metadata_sha256") != fingerprint(value)
                or not isinstance(value.get("key"), str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{43}", value["key"])
            ):
                raise ValueError("Invalid lobby record")
            key = value.pop("key")
            del value["metadata_sha256"]
            if value != self.profile:
                raise ValueError("Lobby profile mismatch")
        except (OSError, ValueError, RecursionError):
            self.inactive = True
            log.warning(
                "Saved lobby unavailable. Check the original viewer origin, backend and private file."
            )
            return None
        self.saved = True
        return Link(token=key)

    def keep(self, link):
        if self.inactive:
            raise Refused("Check the saved lobby for this studio port before keeping another.")
        data = {**self.profile, "key": link.token}
        data["metadata_sha256"] = fingerprint(data)
        try:
            if self.path.is_symlink() or (self.path.exists() and not regular(self.path)):
                raise OSError("Unexpected lobby file")
            atomic_json(self.path, data)
        except OSError as exc:
            # The rename may have completed before the sync failed. Closing
            # must still remove this file, even when the caller saw an error.
            raise Refused(
                "Could not confirm the saved link. Retry or close this lobby before restarting.", 503
            ) from exc
        self.saved = True

    def remove(self):
        try:
            if self.path.exists() or self.path.is_symlink():
                if not regular(self.path):
                    raise ValueError("Unexpected lobby file")
                self.path.unlink()
            sync_dir(self.path.parent)
        except (OSError, ValueError) as exc:
            raise Refused(
                "Could not revoke the saved lobby. Check private storage and retry.", 503
            ) from exc
        self.saved = self.inactive = False


def close(studio):
    store = studio.lobby_file
    if store and not store.inactive:
        store.remove()
    if studio.room:
        studio.room.access.listing = None
    studio.lobby = None
    studio.notify()


def control(studio, request):
    """Every listing is explicit. A stale creator tab cannot list a later round."""
    if studio.archived or studio.stage != "ready" or studio.busy == "end":
        raise Refused("Return to a live studio first.")
    action = request.get("action")
    room = studio.room
    if action == "open":
        if not studio.lobby:
            studio.lobby = Link()
    elif not studio.lobby or request.get("lobby") != studio.lobby.id:
        raise Refused("This lobby has changed. Open the lobby controls again.")
    elif action == "close":
        return close(studio)
    elif action == "keep":
        if not studio.lobby_file:
            raise Refused("This studio has no lobby storage.")
        studio.lobby_file.keep(studio.lobby)
    elif action in ("list", "hide"):
        if not room or not room.active or request.get("room") != room.access.id:
            raise Refused("Choose the current playtest.")
        if action == "list":
            if room.access.private or room.access.paused or studio.ops.reason:
                raise Refused("Only an open chat room can be listed.")
            if not secret_equal(request.get("invite"), room.invite):
                raise Refused("Room access has changed. Check the current link.")
            room.access.listing = room.access.listing or Link()
        else:
            room.access.listing = None
    else:
        raise Refused("Unknown lobby action.", 400)
    studio.notify()


def creator(studio):
    if not studio.lobby or studio.archived or studio.saved_session:
        return None
    room = studio.room
    return {
        "id": studio.lobby.id,
        "key": studio.lobby.token,
        "kept": bool(studio.lobby_file and studio.lobby_file.saved),
        "inactive": bool(studio.lobby_file and studio.lobby_file.inactive),
        "listed": bool(room and room.active and room.access.listing),
    }


def current(studio, key):
    if not studio.lobby or not secret_equal(key, studio.lobby.token):
        raise Refused("This stream lobby is closed. Ask the creator for the current link.", 410)
    room = studio.room
    if room and room.active and room.access.listing and not room.access.private:
        return room
    return None


def view(room):
    if not room:
        return {"room": None}
    paused = room.access.paused or bool(room.studio.ops.reason)
    free = sum(s.available for s in room.seats)
    # No names, player data, notes, raw credentials or worker identifiers.
    return {
        "room": {
            "id": room.access.listing.id,
            "title": room.studio.bundle.title if room.studio.bundle else "Neon Quay",
            "prompt": room.prompt,
            "tick": room.point.state["tick"],
            "expires": until(room.until),
            "seats": room.limits.seats,
            "free": free,
            "waiting": len(room.waiting),
            "limit": room.limits.queue,
            "paused": paused,
        }
    }


def listing(room, selected):
    if not room or selected != room.access.listing.id:
        raise Refused("This round has changed. Check the lobby again.", 409)
    return room


def enter(room, selected):
    room = listing(room, selected)
    if room.access.paused or room.studio.ops.reason:
        raise Refused("New arrivals are paused.")
    if len(room.waiting) >= room.limits.queue and not any(s.available for s in room.seats):
        raise Refused("This round is full. Check back soon.", 429, retry_after=10)
    # The viewer still has to pass the usual admission checks at /api/join.
    # Hiding this round invalidates the entry without changing direct invites.
    return {"entry": room.access.listing.token}
