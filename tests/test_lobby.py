"""A kept waiting link must never carry a listing or room credentials across a restart."""

import json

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
