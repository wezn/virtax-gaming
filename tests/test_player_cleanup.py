"""Removal and file failures against two synthetic, local-only player namespaces."""

import asyncio
import fcntl
import json
import os
import shutil
import sqlite3
from contextlib import contextmanager

import pytest

from tools.launcher import accounts_fixture as fx
from tools.launcher import flight_save, identity, player_cleanup, players
from tools.launcher.accounts import AccessDenied, Accounts
from tools.launcher.device_fixture import Native
from tools.launcher.local_files import directory

BUILD = "a" * 64


def payload(flag):
    return flight_save.FLIGHT.pack(1, 3, 121, 0, 0, 0.25, 40, 2, 1, 1, 3.25, bytes([flag]) * 16)


def files(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def pair(tmp_path):
    store = Accounts(tmp_path / "store.db", players=tmp_path / "players")
    users = []
    for index, label in enumerate(("A", "B"), start=1):
        user = store.sign_in("id", label, invite=store.invite(["slipstream"], name=label, quota=1))
        slot = flight_save.Slot(store.storage(user.id), user.id, BUILD)
        slot.save(payload(index), "")
        users.append(slot)
    return store, *users


def purge(store, slot, units=()):
    return player_cleanup.purge(store, slot.player, reservations=lambda: units, confirm=slot.player)


def test_preview_then_exact_confirmation_removes_only_the_named_player(pair, capsys):
    store, alice, bob = pair
    expected = files(bob.storage)
    extra = alice.storage / "saves" / flight_save.STAGING
    extra.write_bytes(b"abandoned")
    extra.chmod(0o600)
    old = files(alice.storage)
    with pytest.raises(ValueError, match="Revoke"):
        purge(store, alice)
    store.revoke_user(alice.player)
    active = identity.unit(bob.player, "slipstream")
    with pytest.raises(ValueError, match="VM"):
        purge(store, alice, [active, identity.unit(alice.player, "range")])
    with pytest.raises(ValueError, match="Repeat"):
        player_cleanup.purge(store, alice.player, reservations=list, confirm=bob.player)
    with pytest.raises(ValueError, match="Invalid player"):
        player_cleanup.purge(store, "../" + bob.player, reservations=list)

    def cli(*args):
        return players.admin(["purge", alice.player, *args], accounts=store, reservations=lambda: [active])

    cli()
    report = json.loads(capsys.readouterr().out)
    assert report == {
        "player": alice.player,
        "files": 3,
        "bytes": sum(map(len, old.values())),
        "removed": False,
    }
    assert old == files(alice.storage)
    cli("--confirm", alice.player)
    assert json.loads(capsys.readouterr().out) == {**report, "removed": True}
    assert not alice.storage.exists() and files(bob.storage) == expected
    assert len(store.users()) == len(store.invites()) == 1
    assert store.user(bob.player)
    with pytest.raises(ValueError, match="Revoke"):
        purge(store, alice)
    with pytest.raises(AccessDenied, match="invited"):
        store.sign_in("id", "A")
    clean = store.sign_in("id", "A", invite=store.invite(["range"], name="A"))
    assert clean.id != alice.player and set(os.listdir(store.storage(clean.id))) == {identity.FILE}


@pytest.mark.parametrize("busy", ["library", "save", "profiles"])
def test_in_use_player_or_pinned_flight_blocks_purge_but_never_bob(pair, busy):
    store, alice, bob = pair
    store.revoke_user(alice.player)
    if busy == "library":
        lock = identity.locked(alice.storage, alice.player)
    elif busy == "save":
        lock = alice.pinned(alice.describe()["revision"])
    else:
        (alice.storage / "profiles").mkdir(mode=0o700)
        lock = directory(alice.storage / "profiles")
    before = files(alice.storage)
    with lock as handle:
        if busy == "profiles":
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(ValueError, match="still has"):
            purge(store, alice)
        assert files(alice.storage) == before
        assert bob.load(bob.describe()["revision"]) == payload(2)
    assert purge(store, alice)["removed"]


@pytest.mark.parametrize(
    "damage",
    [
        "file-link",
        "dir-link",
        "hardlink",
        "fifo",
        "other-id",
        "wrong-save",
        "unexpected",
        "loose",
        "root-link",
        "absent",
    ],
)
def test_refuse_ambiguous_data_before_unlinking_anything(pair, damage, tmp_path):
    store, alice, bob = pair
    store.revoke_user(alice.player)
    original = files(bob.storage)
    save = alice.storage / "saves" / (alice.key + ".0")
    target = bob.storage / "saves" / (bob.key + ".0")
    record = alice.storage / identity.FILE
    match damage:
        case "file-link":
            (alice.storage / "shelf.json").symlink_to(target)
        case "dir-link":
            (alice.storage / "profiles").symlink_to(bob.storage)
        case "hardlink":
            (alice.storage / "shelf.tmp").hardlink_to(target)
        case "fifo":
            os.mkfifo(alice.storage / identity.STAGING, mode=0o600)
        case "other-id":
            shutil.copyfile(bob.storage / identity.FILE, record)
        case "wrong-save":
            shutil.copyfile(target, save)
        case "unexpected":
            (alice.storage / "owner").write_text("not managed by the player service")
        case "loose":
            record.chmod(0o644)
        case "root-link":
            alice.storage.rename(tmp_path / "hold")
            alice.storage.symlink_to(bob.storage)
        case "absent":
            alice.storage.rename(tmp_path / "hold")
    with pytest.raises((OSError, ValueError)):
        purge(store, alice)
    assert store.users()[0]["revoked"] and len(store.users()) == 2
    assert files(bob.storage) == original
    if damage not in ("root-link", "absent"):
        assert save.exists() and record.exists()
    with store.connect() as db:
        assert not db.execute("SELECT * FROM pending_removals").fetchall()


@pytest.mark.parametrize("point", ["file", "directory", "database"])
def test_interrupted_deletion_can_resume_after_restart(pair, point, monkeypatch):
    store, alice, bob = pair
    other = files(bob.storage)
    store.revoke_user(alice.player)
    unlink, rmdir, erase = os.unlink, os.rmdir, player_cleanup.erase

    def interrupted_unlink(name, **kwargs):
        if name == identity.FILE:
            raise InterruptedError
        return unlink(name, **kwargs)

    def interrupted_rmdir(name, **kwargs):
        if name == alice.player:
            raise InterruptedError
        return rmdir(name, **kwargs)

    def before_commit(*args):
        erase(*args)
        raise InterruptedError

    with monkeypatch.context() as patch:
        if point == "file":
            patch.setattr(os, "unlink", interrupted_unlink)
        elif point == "directory":
            patch.setattr(os, "rmdir", interrupted_rmdir)
        else:
            patch.setattr(player_cleanup, "erase", before_commit)
        with pytest.raises(InterruptedError):
            purge(store, alice)
    reopened = Accounts(store.path, players=store.players)
    assert len(reopened.users()) == 2 and reopened.users()[0]["revoked"]
    assert files(bob.storage) == other
    assert purge(reopened, alice)["removed"]
    assert files(bob.storage) == other and len(reopened.users()) == 1


def test_player_shelf_and_contract_refuse_moved_or_linked_data_and_keep_the_previous_write(
    pair, monkeypatch
):
    store, alice, bob = pair
    user = store.user(alice.player)
    private = players.PlayerLibrary(user, alice.storage)
    shelf = {"favorites": ["slipstream"], "recent": [], "shortcuts": {}}
    private.write_shelf(shelf)
    original = files(bob.storage)
    with monkeypatch.context() as patch:

        def fail(*args, **kwargs):
            raise OSError("interrupted rename")

        patch.setattr(os, "replace", fail)
        with pytest.raises(OSError):
            private.write_shelf({**shelf, "favorites": []})
        with pytest.raises(OSError):
            identity.write(alice.storage, {**user.contract(), "games": ["range"]})
    assert private.shelf() == shelf and identity.read(alice.storage) == user.contract()
    (alice.storage / "shelf.tmp").symlink_to(bob.storage / identity.FILE)
    with pytest.raises(OSError):
        private.write_shelf(shelf)
    with pytest.raises(ValueError):
        identity.write(alice.storage, store.user(bob.player).contract())
    assert files(bob.storage) == original


def test_a_directory_collision_or_failed_sync_cannot_spend_an_invitation(pair, monkeypatch):
    store, alice, bob = pair
    ticket = store.invite(["range"], name="C")
    snapshots = [files(slot.storage) for slot in (alice, bob)]
    orphan = store.players / ("u" + "0" * 12)
    orphan.mkdir(mode=0o700)
    (orphan / "previous").write_bytes(b"untouched")
    with monkeypatch.context() as patch:
        patch.setattr("secrets.token_hex", lambda n: "0" * (2 * n))
        with pytest.raises(FileExistsError):
            store.sign_in("id", "C", invite=ticket)
    assert (orphan / "previous").read_bytes() == b"untouched"
    with monkeypatch.context() as patch:

        def full(*args):
            raise OSError("out of space")

        patch.setattr(os, "fsync", full)
        with pytest.raises(OSError):
            store.sign_in("id", "C", invite=ticket)
    assert set(store.players.iterdir()) == {alice.storage, bob.storage, orphan}
    assert store.check_invite(ticket) and len(store.users()) == 2
    assert [files(slot.storage) for slot in (alice, bob)] == snapshots


async def test_purge_one_native_player_with_a_live_peer_cascades_only_their_grants(monkeypatch):
    monkeypatch.setattr(players, "SWEEP_SECONDS", 0.1)
    async with (
        fx.stack(b"frame", native_pairing=True) as s,
        fx.Browser(s) as alice,
        fx.Browser(s) as bob,
        Native(s) as a,
        Native(s) as b,
    ):
        await alice.sign_in("alice", invite=s.invite())
        await bob.sign_in("bob", invite=s.invite())
        at, bt = await a.pair(alice), await b.pair(bob)
        _, _, screen = await a.launch("range")
        _, started, other = await b.launch("range")
        assert await fx.frame(screen) and await fx.frame(other)
        owner = s.accounts.resolve(alice.cookie().value).user.id
        peer = s.accounts.resolve(bob.cookie().value).user.id
        path = s.accounts.storage(owner)
        sibling = s.accounts.storage(peer)
        old = files(sibling)
        assert s.accounts.revoke_user(owner)
        assert await fx.closed(screen) == 4401
        async with asyncio.timeout(4):
            while True:
                try:
                    if player_cleanup.purge(s.accounts, owner, reservations=s.units, confirm=owner)[
                        "removed"
                    ]:
                        break
                except ValueError as exc:
                    assert "still" in str(exc)
                    await asyncio.sleep(0.025)
        assert not path.exists() and files(sibling) == old
        with s.accounts.connect() as db:
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
            assert db.execute("SELECT count(*) FROM native_devices").fetchone()[0] == 1
            assert db.execute("SELECT count(*) FROM refreshes").fetchone()[0] == 1
            assert db.execute("SELECT count(*) FROM sessions").fetchone()[0] == 2
        assert (await a.renew(at["refresh_token"]))[0] == 400
        status, tokens = await b.renew(bt["refresh_token"])
        assert status == 200
        await b.use(tokens)
        assert (await b.library())[1]["session"]["sid"] == started["session"]["sid"]
        await other.send_str('["key","KeyB",true]')
        async with asyncio.timeout(3):
            while not s.rooms[peer, "range"][0].machine.inputs:  # noqa: ASYNC110
                await asyncio.sleep(0.02)
        assert await fx.frame(other)
        await other.close()


@pytest.mark.parametrize("link", ["symlink", "hardlink", "fifo"])
def test_redirected_account_database_is_refused_before_chmod(tmp_path, link):
    target = tmp_path / "other"
    target.write_bytes(b"preserve")
    target.chmod(0o640)
    path = tmp_path / "account.db"
    if link == "symlink":
        path.symlink_to(target)
    elif link == "hardlink":
        path.hardlink_to(target)
    else:
        os.mkfifo(path)
    with pytest.raises(OSError):
        Accounts(path, players=tmp_path / "players")
    assert target.read_bytes() == b"preserve" and target.stat().st_mode & 0o777 == 0o640


@pytest.mark.parametrize("change", ["other-player", "absent", "damaged", "linked"])
def test_reopened_storage_requires_the_original_account_before_shelf_or_save_access(pair, tmp_path, change):
    store, alice, bob = pair
    library = players.PlayerLibrary(store.user(alice.player), alice.storage)
    other = players.PlayerLibrary(store.user(bob.player), bob.storage)
    other.write_shelf({"favorites": ["slipstream"], "recent": [], "shortcuts": {}})
    assert not library.shelf()["favorites"]
    original = files(bob.storage)
    revision = alice.describe()["revision"]
    with identity.locked(alice.storage, alice.player):
        # A tenant keeps a directory lock for its lifetime. A restore can
        # still replace the name while that original descriptor is open.
        alice.storage.rename(tmp_path / "previous")
        if change == "other-player":
            shutil.copytree(bob.storage, alice.storage)
        else:
            alice.storage.mkdir(mode=0o700)
            owner = alice.storage / identity.FILE
            if change == "damaged":
                owner.touch(mode=0o600)
            if change == "linked":
                owner.symlink_to(bob.storage / identity.FILE)
        before = files(alice.storage)
        with pytest.raises(ValueError):
            library.shelf()
        with pytest.raises((ValueError, OSError)):
            library.write_shelf({"favorites": [], "recent": [], "shortcuts": {}})
        assert alice.describe()["status"] == "unavailable"
        with pytest.raises(OSError):
            alice.load(revision)
        # A different build has no generations whose checksums would catch the swap.
        new = flight_save.Slot(alice.storage, alice.player, "b" * 64)
        with pytest.raises(OSError):
            new.save(payload(3), "")
        assert files(alice.storage) == before
        assert files(bob.storage) == original


def test_moved_shelf_cannot_be_read_replaced_or_purged_as_another_player(pair):
    store, alice, bob = pair
    a = players.PlayerLibrary(store.user(alice.player), alice.storage)
    b = players.PlayerLibrary(store.user(bob.player), bob.storage)
    b.write_shelf({"favorites": ["slipstream"], "recent": [], "shortcuts": {}})
    shutil.copy(b.state, a.state)
    before = files(alice.storage), files(bob.storage)
    with pytest.raises(ValueError):
        a.shelf()
    with pytest.raises(ValueError):
        a.write_shelf({"favorites": [], "recent": [], "shortcuts": {}})
    store.revoke_user(alice.player)
    with pytest.raises(ValueError):
        purge(store, alice)
    assert (files(alice.storage), files(bob.storage)) == before
    assert b.shelf()["favorites"] == ["slipstream"]


def test_existing_untagged_shelf_is_preserved_and_bound_on_the_next_edit(pair):
    store, alice, _ = pair
    user = store.user(alice.player)
    a = players.PlayerLibrary(user, alice.storage)
    legacy = {"favorites": ["slipstream"], "recent": [], "shortcuts": {}}
    a.state.touch(mode=0o600)
    a.state.write_text(json.dumps(legacy))
    before = a.state.read_bytes()
    assert a.shelf() == legacy and a.state.read_bytes() == before
    a.write_shelf({**legacy, "recent": ["slipstream"]})
    assert json.loads(a.state.read_bytes())["player"] == user.id
    assert a.shelf() == {**legacy, "recent": ["slipstream"]}


async def test_live_library_rejects_a_directory_restored_from_the_wrong_account():
    async with fx.stack(b"frame") as s, fx.Browser(s) as alice, fx.Browser(s) as bob:
        await alice.sign_in("alice", invite=s.invite())
        await bob.sign_in("bob", invite=s.invite())
        assert (await alice.library())[1]["favorites"] == []
        assert (await bob.api("shelf", {"favorite": "slipstream", "enabled": True}))[0] == 200
        _, state, peer = await bob.launch("range")
        try:
            assert await fx.frame(peer)
            a = s.accounts.storage((await (await alice.refresh()).json())["player"])
            b = s.accounts.storage((await (await bob.refresh()).json())["player"])
            backup = a.rename(s.folder / "hold")
            shutil.copytree(b, a)
            before = files(a), files(b)
            assert (await alice.library())[0] == 409
            assert (await alice.api("shelf", {"favorite": "range", "enabled": True}))[0] == 409
            assert (files(a), files(b)) == before
            assert await fx.frame(peer)
            info = (await bob.library())[1]
            assert info["session"]["sid"] == state["session"]["sid"] and info["favorites"] == ["slipstream"]
            a.rename(s.folder / "wrong-copy")
            backup.rename(a)
            assert (await alice.library())[1]["favorites"] == []
            # A healthy shelf can still have an unsafe abandoned write.
            (a / identity.SHELF_STAGING).symlink_to(b / identity.SHELF)
            status, reply = await alice.api("shelf", {"favorite": "range", "enabled": True})
            assert status == 409 and "private shelf" in reply["error"] and str(a) not in reply["error"]
            assert files(b) == before[1] and await fx.frame(peer)
        finally:
            await peer.close()


def test_a_complete_foreign_staging_file_blocks_replacement_and_removal(pair):
    store, alice, bob = pair
    a = players.PlayerLibrary(store.user(alice.player), alice.storage)
    b = players.PlayerLibrary(store.user(bob.player), bob.storage)
    shelf = {"favorites": [], "recent": ["slipstream"], "shortcuts": {}}
    b.write_shelf(shelf)
    stage = alice.storage / identity.SHELF_STAGING
    shutil.copy(b.state, stage)
    assert a.shelf()["recent"] == []
    with pytest.raises(ValueError, match="Mismatched"):
        a.write_shelf(shelf)
    store.revoke_user(alice.player)
    with pytest.raises(ValueError, match="Mismatched"):
        purge(store, alice)
    assert stage.read_bytes() == b.state.read_bytes()
    # A partial local write remains recoverable without adopting any of it.
    stage.write_bytes(b'{"favorites":')
    assert purge(store, alice)["removed"]
    assert b.shelf() == shelf


def test_no_oversize_or_unrecognized_shelf_can_replace_or_erase_expected_data(pair):
    store, alice, bob = pair
    private = players.PlayerLibrary(store.user(alice.player), alice.storage)
    shelf = {"favorites": ["slipstream"], "recent": [], "shortcuts": {}}
    private.write_shelf(shelf)
    with pytest.raises(ValueError, match="full"):
        private.write_shelf({**shelf, "favorites": ["range"] * 8192})
    assert private.shelf() == shelf
    private.state.write_text(json.dumps({**shelf, "unrelated": "unexpected data"}))
    before = files(alice.storage), files(bob.storage)
    store.revoke_user(alice.player)
    with pytest.raises(ValueError, match="Invalid"):
        purge(store, alice)
    assert before == (files(alice.storage), files(bob.storage))


@pytest.mark.parametrize("kind", ["contract", "flight", "legacy-flight", "oversize", "two-stages"])
def test_never_overwrite_or_remove_a_suspect_abandoned_write(pair, kind):
    store, alice, bob = pair
    folder = alice.storage / "saves"
    source = bob.storage / "saves" / (bob.key + ".0")
    revision = alice.describe()["revision"]
    if kind == "contract":
        shutil.copy(bob.storage / identity.FILE, alice.storage / identity.STAGING)
    elif kind == "oversize":
        stage = folder / alice.staging
        stage.touch(mode=0o600)
        stage.write_bytes(bytes(flight_save.RECORD.size + 1))
    elif kind == "two-stages":
        (folder / alice.staging).touch(mode=0o600)
        (folder / flight_save.STAGING).touch(mode=0o600)
    else:
        shutil.copy(source, folder / (alice.staging if kind == "flight" else flight_save.STAGING))
    before = files(alice.storage), files(bob.storage)
    with pytest.raises(ValueError):
        if kind == "contract":
            identity.write(alice.storage, {**store.user(alice.player).contract(), "games": ["range"]})
        else:
            alice.save(payload(3), revision)
    assert alice.load(revision) == payload(1)
    store.revoke_user(alice.player)
    with pytest.raises(ValueError):
        player_cleanup.purge(store, alice.player, reservations=list)
    with pytest.raises(ValueError):
        purge(store, alice)
    assert before == (files(alice.storage), files(bob.storage))


@pytest.mark.parametrize("legacy", [False, True])
def test_checked_staging_is_discarded_not_promoted_even_after_a_build_change(pair, legacy):
    _, alice, _ = pair
    folder = alice.storage / "saves"
    stage = folder / (flight_save.STAGING if legacy else alice.staging)
    shutil.copy(folder / (alice.key + ".0"), stage)
    revision = alice.describe()["revision"]
    new = flight_save.Slot(alice.storage, alice.player, "b" * 64)
    assert new.describe()["status"] == "incompatible"
    assert new.load(new.save(payload(3), "")) == payload(3)
    assert not stage.exists() and alice.load(revision) == payload(1)


def test_purge_after_a_crash_before_the_first_save_rename_checks_that_build(pair):
    store, alice, bob = pair
    folder = alice.storage / "saves"
    (folder / (alice.key + ".0")).rename(folder / alice.staging)
    assert alice.describe()["status"] == "empty"
    before = files(bob.storage)
    store.revoke_user(alice.player)
    assert purge(store, alice)["removed"]
    assert not alice.storage.exists() and before == files(bob.storage)


def test_a_new_build_cannot_write_among_foreign_saves_even_with_the_right_player_root(pair, tmp_path):
    store, alice, bob = pair
    (alice.storage / "saves").rename(tmp_path / "previous")
    shutil.copytree(bob.storage / "saves", alice.storage / "saves")
    before = files(alice.storage), files(bob.storage)
    new = flight_save.Slot(alice.storage, alice.player, "b" * 64)
    with pytest.raises(ValueError):
        new.save(payload(3), "")
    store.revoke_user(alice.player)
    with pytest.raises(ValueError):
        purge(store, alice)
    assert before == (files(alice.storage), files(bob.storage))


@pytest.mark.parametrize("change", ["marker", "directory", "extra", "after-commit"])
def test_registration_rollback_spares_changed_storage_and_committed_users(pair, monkeypatch, change):
    store, alice, bob = pair
    ticket = store.invite(["range"], name="C")
    transaction = store.transaction
    before = files(alice.storage), files(bob.storage)
    expected = {}

    @contextmanager
    def interrupted():
        with transaction() as db:
            yield db
            created = next(p for p in store.players.iterdir() if p not in (alice.storage, bob.storage))
            marker = created / identity.FILE
            if change == "marker":
                replacement = created / "restored"
                shutil.copy(marker, replacement)
                replacement.replace(marker)
            if change == "directory":
                created.rename(store.players / "hold")
                shutil.copytree(bob.storage, created)
            if change == "extra":
                (created / "other").write_bytes(b"unrelated")
            expected.update(files(store.players))
            if change != "after-commit":
                raise sqlite3.OperationalError("interrupted")
        raise sqlite3.OperationalError("lost reply")

    with monkeypatch.context() as patch:
        patch.setattr(store, "transaction", interrupted)
        with pytest.raises((sqlite3.OperationalError, ValueError)):
            store.sign_in("issuer", "C", invite=ticket)
    assert expected and files(store.players) == expected
    assert before == (files(alice.storage), files(bob.storage))
    if change == "after-commit":
        user = store.sign_in("issuer", "C")
        assert identity.read(store.storage(user.id)) == user.contract()
        assert len(store.users()) == 3
    else:
        assert store.check_invite(ticket) and len(store.users()) == 2


@pytest.mark.parametrize("change", ["empty", "copy", "marker", "contract"])
def test_registration_rechecks_the_private_directory_before_committing(pair, tmp_path, monkeypatch, change):
    store, alice, bob = pair
    ticket = store.invite(["range"], name="C")
    before = files(alice.storage), files(bob.storage)
    held = tmp_path / "original"
    locked = identity.locked
    replacement = {}

    def restored(path, player, **kwargs):
        if not held.exists():
            record = path / identity.FILE
            if change == "marker":
                record.rename(held)
                shutil.copy(held, record)
            elif change == "contract":
                shutil.copy(record, held)
                record.write_text(json.dumps({"player": player, "role": "player", "games": ["other"]}))
            else:
                path.rename(held)
                if change == "copy":
                    shutil.copytree(held, path)
                else:
                    path.mkdir(mode=0o700)
            replacement.update(player=player, contents=files(path))
        return locked(path, player, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(identity, "locked", restored)
        with pytest.raises((OSError, ValueError)):
            store.sign_in("issuer", "C", invite=ticket)
    target = store.players / replacement["player"]
    assert held.exists() and target.is_dir() and files(target) == replacement["contents"]
    assert before == (files(alice.storage), files(bob.storage))
    assert store.check_invite(ticket) and len(store.users()) == 2
    assert store.sign_in("issuer", "C", invite=ticket).id != replacement["player"]
