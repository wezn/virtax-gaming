"""An opt-in waiting page. Reading it never reserves a seat or reveals a direct invitation."""

from .admission import Link, Refused, secret_equal, until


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
        if room:
            room.access.listing = None
        studio.lobby = None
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
