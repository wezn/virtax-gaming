"""Erase one revoked player's validated records, never an arbitrary file tree."""

import fcntl
import os
import re
from contextlib import ExitStack

from tools.launcher import flight_save, identity, player_profile
from tools.launcher.local_files import directory, private, private_entry

ROOT_FILES = {identity.FILE, identity.STAGING, "shelf.json", "shelf.tmp"}
FLIGHT = re.compile(r"slipstream-([a-f0-9]{64})-([1-3])\.([01])")


def revoked(db, player):
    row = db.execute(
        "SELECT revoked, p.player IS NOT NULL AS pending FROM users"
        " LEFT JOIN pending_removals p ON users.id = p.player WHERE users.id = ?",
        (player,),
    ).fetchone()
    if not row or row["revoked"] is None:
        raise ValueError("Revoke that player first. An expired account also needs revocation.")
    return bool(row["pending"])


def idle(player, reservations):
    # RuntimeDirectory exists both before the first state and during teardown.
    if any(identity.owner(name) == player for name in reservations()):
        raise ValueError("That player's VM is still present. Retry after shutdown.")


def verify_flight(storage, player, folder, name):
    if name == flight_save.STAGING:
        return
    if not (match := FLIGHT.fullmatch(name)):
        raise ValueError("Unexpected file in private saves.")
    build, slot, index = match.groups()
    # Check the same player-bound revision as a restore would. An apparently
    # valid file moved from someone else's folder must stop the whole plan.
    record = flight_save.Slot(storage, player, build, int(slot))._read(folder, int(index))
    if not record:
        raise ValueError("A saved flight changed during inspection.")


def plan(stack, storage, player, folder):
    identity.contract_at(folder, player)
    files, folders = [], []

    def record(parent, name):
        info = private_entry(parent, name)
        if info is None:
            raise ValueError("A private file changed during inspection.")
        files.append((parent, name, info))

    for name in os.listdir(folder):
        if name in ROOT_FILES:
            if name != identity.FILE:
                record(folder, name)
            continue
        if name not in ("saves", "profiles"):
            raise ValueError("Unexpected data in player storage. Inspect it privately.")
        child = stack.enter_context(directory(name, parent=folder))
        info = private(child)
        if info.st_dev != os.fstat(folder).st_dev:
            raise ValueError("Refusing to cross a player storage boundary.")
        fcntl.flock(child, fcntl.LOCK_EX | fcntl.LOCK_NB)
        folders.append((name, info))
        if name == "profiles":
            player_profile.validate_files(child, player)
        for entry in os.listdir(child):
            record(child, entry)
            if name == "saves":
                verify_flight(storage, player, child, entry)
            elif entry not in (player_profile.FILE, player_profile.STAGING):
                raise ValueError("Unsupported profile data. Inspect it privately.")
    return files, folders, private_entry(folder, identity.FILE)


def same(parent, name, expected):
    if not os.path.samestat(expected, os.stat(name, dir_fd=parent, follow_symlinks=False)):
        raise ValueError("Private storage changed during removal.")


def erase(parent, player, folder, files, folders, marker):
    # All locks and checks precede the first unlink. A partial deletion is
    # safe to resume because the identity stays until all the data is gone.
    same(parent, player, os.fstat(folder))
    for fd, name, info in files:
        same(fd, name, info)
        os.unlink(name, dir_fd=fd)
    for name, info in folders:
        same(folder, name, info)
        os.rmdir(name, dir_fd=folder)
    os.fsync(folder)
    if marker is not None:
        same(folder, identity.FILE, marker)
        os.unlink(identity.FILE, dir_fd=folder)
        os.fsync(folder)
    same(parent, player, os.fstat(folder))
    os.rmdir(player, dir_fd=parent)
    os.fsync(parent)


def purge(accounts, player, *, reservations, confirm=None):
    """With no confirmation, perform exactly the checks and report only counts."""
    identity.check(player)
    if confirm is not None and confirm != player:
        raise ValueError("Repeat the exact player ID after --confirm.")
    with accounts.connect() as db:
        pending = revoked(db, player)
    idle(player, reservations)
    storage = accounts.players / player
    result = {"player": player, "files": 0, "bytes": 0, "removed": False}
    try:
        with ExitStack() as stack:
            try:
                parent, folder = stack.enter_context(identity.locked(storage, player, exclusive=True))
            except FileNotFoundError:
                # Only accept a missing directory after a confirmed, recorded
                # removal. A missing storage mount must never count as success.
                if not pending:
                    raise ValueError("Player storage is missing. Check it privately.") from None
                with directory(accounts.players) as parent:
                    private(parent)
                    if os.path.lexists(storage):
                        raise ValueError("Player storage changed. Retry.") from None
                    os.fsync(parent)
            else:
                files, folders, marker = plan(stack, storage, player, folder)
                result["files"] = len(files) + int(marker is not None)
                result["bytes"] = sum(info.st_size for _, _, info in files) + (
                    marker.st_size if marker else 0
                )
                if confirm is None:
                    return result
                idle(player, reservations)
                # Commit the intent separately. Never hold the shared database
                # writer lock over filesystem deletion and directory syncs.
                with accounts.transaction() as db:
                    revoked(db, player)
                    db.execute("INSERT OR IGNORE INTO pending_removals VALUES (?)", (player,))
                erase(parent, player, folder, files, folders, marker)
    except BlockingIOError:
        raise ValueError("That player still has a library, save or profile open. Retry shortly.") from None

    if confirm is not None:
        with accounts.transaction() as db:
            if not revoked(db, player):
                raise ValueError("Removal was not recorded.")
            db.execute("DELETE FROM sessions WHERE user_id = ?", (player,))
            db.execute("DELETE FROM identities WHERE user_id = ?", (player,))
            db.execute("DELETE FROM invites WHERE user_id = ?", (player,))
            db.execute("DELETE FROM users WHERE id = ?", (player,))
        result["removed"] = True
    return result
