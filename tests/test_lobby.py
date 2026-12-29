"""A kept waiting link must never carry a listing or room credentials across a restart."""

import asyncio
import json
import time

import pytest
from test_room import reject

from serve import lobby, storage
from serve.admission import Link, Refused

ORIGIN = "https://play.example.com"


def store(tmp_path, port=7850, audience=ORIGIN, engine="Virtax GPU"):
    return lobby.LobbyFile(tmp_path, port, audience, engine)


async def change(studio, action, **data):
    body = {"op": "lobby", "action": action, "lobby": studio.lobby.id if studio.lobby else None}
    return await studio.command(studio.secret, body | data)


@pytest.mark.parametrize("replace", [False, True])
async def test_one_step_listing_waits_for_verified_copies_and_never_follows_replacement(
    studio, monkeypatch, replace
):
    await change(studio, "open")
    link = studio.lobby
    body = {"op": "share", "list_in": link.id, "version": studio.source_version, "prompt": "Make a move"}
    for invalid in ({"list_in": None}, {"list_in": "old"}, {"private": True}, {"version": -1}):
        with reject(409):
            await studio.command(studio.secret, body | invalid)
        assert studio.room is None
    starting, proceed = asyncio.Event(), asyncio.Event()
    restore = studio.engine.restore

    async def prepare(*args, **kwargs):
        if len(studio.room.seats) == studio.limits.seats - 1:
            starting.set()
            await proceed.wait()
        return await restore(*args, **kwargs)

    monkeypatch.setattr(studio.engine, "restore", prepare)
    warming = asyncio.create_task(studio.command(studio.secret, body))
    try:
        await asyncio.wait_for(starting.wait(), 5)
        assert not lobby.current(studio, link.token) and not studio.room.access.listing
        if replace:
            await change(studio, "close")
            await change(studio, "open")
    finally:
        proceed.set()
    if replace:
        with reject(409):
            await warming
        assert not lobby.current(studio, studio.lobby.token) and not studio.room.access.listing
        with reject(410):
            lobby.current(studio, link.token)
    else:
        assert await warming == {"listed_room": studio.room.access.id}
        assert lobby.current(studio, link.token) is studio.room
        assert lobby.view(studio.room)["room"]["prompt"] == body["prompt"]
    assert studio.room.active and not studio.room.players and len(studio.room.seats) == studio.limits.seats
    await studio.end()
    await studio.command(studio.secret, {"op": "share"})
    assert not lobby.current(studio, studio.lobby.token) and not studio.room.access.listing


async def test_lobby_card_is_timed_explicit_and_clears_on_room_and_link_changes(studio):
    await change(studio, "open")
    with reject(409):
        await change(studio, "show-card", room=None)
    studio.audience = ORIGIN
    with reject(409):
        await change(studio, "show-card")
    with reject(409):
        await change(studio, "show-card", lobby="expired", room=None)
    await change(studio, "show-card", room=None)
    wall, frames = studio.wall()
    scene = wall["card"]
    assert scene["lobby"] and scene["waiting"] and frames == {0: studio.source.frame}
    assert 118 < studio.card.deadline - time.monotonic() <= 120
    assert studio.card.timer and lobby.creator(studio)["card_until"]
    for key in (studio.secret, studio.lobby.token, studio.wall_key):
        assert key not in json.dumps(wall)
    qr = scene["qr"]
    await change(studio, "hide-card")
    assert not studio.card.timer and not lobby.creator(studio)["card_until"]
    await change(studio, "show-card", room=None)
    studio.rekey("wall", lambda _: None)
    assert "card" not in studio.wall()[0] and not studio.card.timer
    await change(studio, "show-card", room=None)
    await studio.share("This is not listed yet")
    room = studio.room
    assert "card" not in studio.wall()[0] and not studio.card.active
    with reject(409):
        await change(studio, "show-card", room=room.access.id)
    await change(studio, "list", room=room.access.id, invite=room.invite)
    with reject(409):
        await change(studio, "show-card", room=None)
    player = room.admit(room.invite, None)
    with reject(400):
        await studio.command(player.ticket, {"op": "lobby", "action": "show-card"})
    await change(studio, "show-card", room=room.access.id)
    wall, frames = studio.wall()
    assert wall["card"]["qr"] == qr and frames == {0: room.point.first}
    assert wall["card"]["lobby"] and wall["card"]["playing"] == 1
    assert qr not in json.dumps(studio.view(player)[0])
    await change(studio, "hide", room=room.access.id)
    assert "card" not in studio.wall()[0] and not studio.card.timer
    await change(studio, "list", room=room.access.id, invite=room.invite)
    await change(studio, "show-card", room=room.access.id)
    await studio.command(studio.secret, {"op": "access", "action": "pause", "room": room.access.id})
    assert "card" not in studio.wall()[0] and not studio.card.timer
    with reject(409):
        await change(studio, "show-card", room=room.access.id)
    await studio.command(studio.secret, {"op": "access", "action": "resume", "room": room.access.id})
    await change(studio, "show-card", room=room.access.id)
    await change(studio, "close")
    assert "card" not in studio.wall()[0] and not studio.card.timer and studio.lobby is None


async def test_lobby_card_never_publishes_a_pass_or_replaces_a_direct_card_implicitly(studio):
    studio.audience = ORIGIN
    await change(studio, "open")
    await studio.share("Protected", private=True)
    room = studio.room
    with reject(409):
        await change(studio, "show-card", room=room.access.id)
    assert "card" not in studio.wall()[0]
    await studio.command(studio.secret, {"op": "access", "action": "public", "room": room.access.id})
    direct = {"op": "card", "show": True, "room": room.access.id, "invite": room.invite}
    await studio.command(studio.secret, direct)
    assert not studio.wall()[0]["card"]["lobby"]
    await change(studio, "hide-card")
    await change(studio, "close")
    assert studio.card.active and not studio.card.lobby
    await studio.command(studio.secret, direct | {"show": False})
    assert "card" not in studio.wall()[0]


async def test_keeping_a_lobby_persists_only_the_link_and_renewal_requires_consent(studio, room, tmp_path):
    studio.lobby_file = record = store(tmp_path)
    await change(studio, "open")
    original = studio.lobby
    assert not record.path.exists() and not lobby.creator(studio)["kept"]
    await change(studio, "list", room=room.access.id, invite=room.invite)
    listing = room.access.listing
    player = room.admit(listing.token, None)
    with reject(409):
        await change(studio, "keep", lobby="previous")
    with reject(400):
        await studio.command(player.ticket, {"op": "lobby", "action": "keep", "lobby": original.id})
    assert not record.path.exists()
    await change(studio, "keep")
    assert lobby.creator(studio)["kept"] and record.path.stat().st_mode & 0o777 == 0o600
    raw = record.path.read_text()
    assert original.token in raw
    for item in (
        original.id,
        studio.secret,
        studio.wall_key,
        room.invite,
        player.ticket,
        room.access.id,
        listing.token,
        listing.id,
        room.prompt,
    ):
        assert item not in raw
    await change(studio, "keep")
    assert record.path.read_text() == raw
    await studio.end()
    studio.lobby_file = store(tmp_path)
    studio.lobby = studio.lobby_file.restore()
    assert studio.lobby.token == original.token and studio.lobby.id != original.id
    await studio.share("New game")
    assert lobby.current(studio, original.token) is None
    assert not lobby.creator(studio)["listed"]
    with reject(410):
        studio.room.admit(listing.token, None)
    with reject(409):
        await change(studio, "close", lobby=original.id)
    studio.rekey("wall", lambda _: None)
    assert record.path.exists()
    await change(studio, "close")
    assert not record.path.exists() and not studio.lobby
    await change(studio, "open")
    assert studio.lobby.token != original.token
    await change(studio, "keep")
    studio.rekey("all", lambda _: None)
    assert not record.path.exists() and not studio.lobby and not store(tmp_path).restore()


def test_other_origin_backend_or_port_cannot_resume_the_saved_link(tmp_path, caplog):
    link = Link()
    record = store(tmp_path)
    record.keep(link)
    for other in (store(tmp_path, audience=ORIGIN + ":8443"), store(tmp_path, engine="Software replay")):
        assert other.restore() is None and other.inactive
        with pytest.raises(Refused):
            other.keep(Link())
    assert not store(tmp_path, port=8000).restore()
    assert store(tmp_path).restore().token == link.token
    assert link.token not in caplog.text


@pytest.mark.parametrize("issue", ["checksum", "empty", "permissions", "hardlink", "symlink", "size"])
def test_invalid_lobby_record_never_opens_or_leaks_the_old_link(tmp_path, issue, caplog):
    record, link = store(tmp_path), Link()
    record.keep(link)
    path = record.path
    if issue == "checksum":
        data = json.loads(path.read_bytes())
        data["key"] = Link().token
        path.write_text(json.dumps(data))
    elif issue == "empty":
        path.write_bytes(b"")
    elif issue == "permissions":
        path.chmod(0o644)
    elif issue == "hardlink":
        (tmp_path / "other").hardlink_to(path)
    elif issue == "symlink":
        destination = path.rename(tmp_path / "other")
        path.symlink_to(destination)
    else:
        path.write_text(path.read_text() + " " * 4096)
    fresh = store(tmp_path)
    assert fresh.restore() is None and fresh.inactive and not fresh.saved
    assert link.token not in caplog.text
    if issue in ("hardlink", "symlink"):
        with pytest.raises(Refused):
            fresh.remove()
        assert (tmp_path / "other").exists()


async def test_failed_write_can_be_revoked_and_failed_unlink_is_never_acknowledged(
    studio, tmp_path, monkeypatch
):
    def fail(_):
        raise OSError("Cannot sync")

    studio.lobby_file = record = store(tmp_path)
    await change(studio, "open")
    with monkeypatch.context() as m:
        m.setattr(storage, "sync_dir", fail)
        with reject(503):
            await change(studio, "keep")
        assert record.path.exists() and not record.saved
    await change(studio, "close")
    assert not record.path.exists()
    await change(studio, "open")
    await change(studio, "keep")
    old = studio.lobby
    with monkeypatch.context() as m:
        m.setattr(lobby, "sync_dir", fail)
        with reject(503):
            await change(studio, "close")
        assert studio.lobby == old
    await change(studio, "close")
    assert not studio.lobby and not record.path.exists()
