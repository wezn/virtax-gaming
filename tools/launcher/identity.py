"""The player identity contract shared by accounts, libraries, VM units and vm_service.

A player is known everywhere by one stable internal ID from tools.launcher.accounts.
Provider issuers, subjects, names and email addresses never leave the accounts
database. Each layer checks the same facts:

- accounts issues IDs matching PLAYER and writes identity.json into the player's
  protected storage for their library instance
- standby names the player's VM unit unit(player, game) and passes ENV
- vm_service refuses to run a player VM outside that unit's runtime directory
  and records the ID in state.json
- the library offers a VM only when its state.json names the same player

Guests and the GPU worker receive no identity. Player VMs start from shared,
read-only builder images that never accepted input, and get a new disk, so no
progress, store session or profile crosses between players.
"""

import fcntl
import json
import os
import re
from contextlib import ExitStack, contextmanager
from pathlib import Path

from tools.launcher.library import ID
from tools.launcher.local_files import (
    directory,
    open_regular,
    private,
    private_bytes,
    private_entry,
    publish,
)

ENV = "VIRTAX_PLAYER_ID"
PLAYER = re.compile("u[0-9a-f]{12}")
PREFIX = "virtax-player-"
FILE = "identity.json"
STAGING = "identity.tmp"
SHELF = "shelf.json"
SHELF_STAGING = "shelf.tmp"
SHELF_LIMIT = 32768
VM_STATE_LIMIT = 64 * 1024


def check(player):
    if not isinstance(player, str) or not PLAYER.fullmatch(player):
        raise ValueError("Invalid player ID")
    return player


def unit(player, game):
    """The only unit name a player's VM for this game may use."""
    if not isinstance(game, str) or not ID.fullmatch(game):
        raise ValueError("Invalid game ID")
    return f"{PREFIX}{check(player)}-{game}"


def owner(name):
    """The player who owns a unit or runtime directory name, or None for the host."""
    if not name.startswith(PREFIX):
        return None
    # Malformed names still count as a player's, so callers never mistake them for the host's.
    return name.removeprefix(PREFIX).split("-", 1)[0]


def vm_state(root, player, game):
    """Read the private state that binds a supervised VM to its player and game."""
    try:
        with directory(root) as folder:
            private(folder)
            raw = private_bytes(folder, "state.json", VM_STATE_LIMIT)
    except FileNotFoundError:
        # A service publishes after startup and removes its state during shutdown.
        return None
    if raw is None:
        return None
    try:
        state = json.loads(raw)
    except RecursionError:
        raise ValueError("Invalid player VM state") from None
    if (
        not isinstance(state, dict)
        or state.get("player") != check(player)
        or not isinstance(state.get("phase"), str)
    ):
        raise ValueError("Player VM ownership is unconfirmed")
    if (session := state.get("session")) is not None and (
        not isinstance(session, dict)
        or session.get("app") != game
        or not isinstance(session.get("sid"), str)
        or not session["sid"]
    ):
        raise ValueError("Player game is unconfirmed")
    return state


def from_environment(directory, game, environ=os.environ):
    """Return the player this VM service runs for, or None for the host owner.

    Raise when a player ID is present but the runtime directory is not that
    player's own unit, so a VM never starts without isolation.
    """
    player = environ.get(ENV) or None
    name = Path(directory).name
    if player is None:
        if name.startswith(PREFIX):
            raise ValueError("A player's VM unit needs its player ID")
        return None
    if name != unit(player, game):
        raise ValueError("A player's VM must run in its own unit")
    return player


def validate(data, player):
    if (
        not isinstance(data, dict)
        or set(data) != {"player", "role", "games"}
        or data["role"] != "player"
        or data["player"] != check(player)
        or not isinstance(data["games"], list)
        or not 1 <= len(data["games"]) <= 64
        or not all(isinstance(game, str) and ID.fullmatch(game) for game in data["games"])
    ):
        raise ValueError("Invalid player contract")
    return data


@contextmanager
def locked(storage, player, *, exclusive=False):
    """Keep the exact player directory in use until its last reader exits."""
    path = Path(storage)
    if path.name != check(player):
        raise ValueError("Wrong player directory")
    with directory(path.parent) as parent, directory(player, parent=parent) as folder:
        root = private(parent)
        current = private(folder)
        fcntl.flock(folder, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        entry = os.stat(player, dir_fd=parent, follow_symlinks=False)
        if root.st_dev != current.st_dev or not os.path.samestat(current, entry):
            raise PermissionError("Player directory changed")
        yield parent, folder


def _record_at(folder, name, limit, staging):
    raw = private_bytes(folder, name, limit)
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        # Only a staging file can be a partial write. Never promote it.
        if staging and (not raw or raw.startswith(b"{")):
            return None
        raise
    except RecursionError:
        raise ValueError("Invalid private record") from None
    if not isinstance(data, dict):
        raise ValueError("Invalid private record")
    return data


def contract_at(folder, player, *, staging=False):
    data = _record_at(folder, STAGING if staging else FILE, 8192, staging)
    if data is None:
        # Older registrations created an empty directory before the first visit.
        if not staging and os.listdir(folder):
            raise ValueError("Missing player contract")
        return None
    return validate(data, player)


@contextmanager
def verified(storage, player, *, game=None):
    """Check the contract on the descriptor used for this operation.

    A live library's shared lock keeps cleanup out, but the host can still
    move a directory over its name. Never trust the name alone on reopen.
    """
    with locked(storage, player) as (_, folder):
        try:
            contract = contract_at(folder, player)
        except ValueError:
            raise PermissionError("Invalid player storage") from None
        if not contract or (game is not None and game not in contract["games"]):
            raise PermissionError("Missing player contract or game grant")
        yield folder


def _validate_shelf(data):
    if (
        not isinstance(data, dict)
        or set(data) != {"favorites", "recent", "shortcuts"}
        or data["shortcuts"] != {}
        or any(
            not isinstance(data[key], list)
            or not all(isinstance(game, str) and ID.fullmatch(game) for game in data[key])
            for key in ("favorites", "recent")
        )
    ):
        raise ValueError("Invalid player shelf")
    return data


def shelf_at(folder, player, *, staging=False):
    data = _record_at(folder, SHELF_STAGING if staging else SHELF, SHELF_LIMIT, staging)
    if data is None:
        return {"favorites": [], "recent": [], "shortcuts": {}}
    # Legacy shelves were untagged. They acquire an ID on their next edit.
    if data.pop("player", player) != player:
        raise ValueError("Mismatched player shelf")
    return _validate_shelf(data)


def publish_shelf(folder, player, shelf):
    # Check again even if the caller read an earlier copy before editing.
    shelf_at(folder, player)
    shelf_at(folder, player, staging=True)
    raw = json.dumps({"player": player, **_validate_shelf(shelf)}).encode()
    if len(raw) > SHELF_LIMIT:
        raise ValueError("Player shelf is full")
    publish(folder, SHELF, SHELF_STAGING, raw)


def publish_contract(folder, contract):
    player = check(contract["player"])
    validate(contract, player)
    if contract_at(folder, player) != contract:
        contract_at(folder, player, staging=True)
        publish(folder, FILE, STAGING, json.dumps(contract).encode())


def provision(root, contract):
    """Reserve a new namespace. Never adopt an existing directory on a collision."""
    with creating(root, contract):
        pass


@contextmanager
def creating(root, contract):
    """Pin the new directory and its marker until the account transaction finishes."""
    player = check(contract["player"])
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with directory(root) as parent:
        private(parent)
        os.mkdir(player, 0o700, dir_fd=parent)
        with directory(player, parent=parent) as folder, ExitStack() as files:
            info = private(folder)
            marker = None

            def verify(current):
                # A restore can change the directory or even replace the
                # identity with an identical copy. Keep both inodes pinned.
                if not os.path.samestat(info, os.fstat(current)):
                    raise ValueError("Player directory changed during setup")
                contents = os.listdir(current)
                if not contents and marker is None:
                    return  # The initial write failed before publication.
                entry = private_entry(current, FILE)
                if (
                    contents != [FILE]
                    or not entry
                    or marker is None
                    or not os.path.samestat(os.fstat(marker.fileno()), entry)
                    or contract_at(current, player) != contract
                ):
                    raise ValueError("Player storage changed during setup")

            def discard():
                with locked(root / player, player, exclusive=True) as (base, current):
                    verify(current)
                    if marker is not None:
                        os.unlink(FILE, dir_fd=current)
                    if os.path.samestat(info, os.stat(player, dir_fd=base, follow_symlinks=False)):
                        os.rmdir(player, dir_fd=base)
                        os.fsync(base)

            try:
                publish_contract(folder, contract)
                marker = files.enter_context(open_regular(folder, FILE))
                os.fsync(parent)
                with locked(root / player, player) as (_, current):
                    verify(current)
            except BaseException:
                discard()
                raise
            yield discard


def write(storage, contract):
    """Publish a player's contract in their protected storage."""
    with locked(storage, contract["player"]) as (_, folder):
        publish_contract(folder, contract)


def read(storage):
    player = Path(storage).name
    with locked(storage, player) as (_, folder):
        if not (contract := contract_at(folder, player)):
            raise ValueError("Missing player contract")
        return contract
