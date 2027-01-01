"""The player identity contract shared by accounts, standby, vm_service and the player server."""

import pytest

from tools.launcher import identity, standby, vm_service
from tools.launcher.accounts import Accounts

PLAYER = "u0123456789ab"


def test_units_are_derived_from_valid_ids_only():
    assert identity.unit(PLAYER, "range") == f"virtax-player-{PLAYER}-range"
    for bad in ("", "abc", "u0123456789ab-x", "../u0123456789ab", None):
        with pytest.raises(ValueError):
            identity.unit(bad, "range")
    with pytest.raises(ValueError):
        identity.unit(PLAYER, "../range")
    assert identity.owner(f"virtax-player-{PLAYER}-my-game") == PLAYER
    assert identity.owner("virtax-range") is None
    assert identity.owner("virtax-player-") == ""


def test_vm_service_refuses_a_player_outside_their_own_unit(tmp_path):
    own = tmp_path / identity.unit(PLAYER, "range")
    assert identity.from_environment(own, "range", {identity.ENV: PLAYER}) == PLAYER
    assert identity.from_environment(tmp_path / "virtax-range", "range", {}) is None
    for directory, environ in (
        (tmp_path / "virtax-range", {identity.ENV: PLAYER}),
        (tmp_path / identity.unit(PLAYER, "slipstream"), {identity.ENV: PLAYER}),
        (tmp_path / identity.unit("u" + "f" * 12, "range"), {identity.ENV: PLAYER}),
        (own, {}),
    ):
        with pytest.raises(ValueError):
            identity.from_environment(directory, "range", environ)


def test_standby_requires_the_contract_unit_and_no_temporary_owner():
    standby.Standby(identity.unit(PLAYER, "range"), player=PLAYER)
    with pytest.raises(ValueError):
        standby.Standby("virtax-range", player=PLAYER)
    with pytest.raises(ValueError):
        standby.Standby(f"virtax-player-{PLAYER}-test-range", game="range", player=PLAYER, owner_pid=1)


def test_accounts_publish_only_the_internal_identity(tmp_path):
    accounts = Accounts(tmp_path / "a.sqlite3", players=tmp_path / "players")
    code = accounts.invite(["range"], name="Sam")
    user = accounts.sign_in("https://issuer.example", "subject-1", invite=code)
    storage = accounts.storage(user.id)
    identity.write(storage, user.contract())
    contract = identity.read(storage)
    assert contract == {"player": user.id, "role": "player", "games": ["range"]}
    assert (storage / identity.FILE).stat().st_mode & 0o777 == 0o600
    text = (storage / identity.FILE).read_text()
    assert "issuer" not in text and "subject" not in text and "Sam" not in text
    assert identity.unit(user.id, "range")


def test_vm_service_records_the_player(tmp_path):
    room = vm_service.VMService(tmp_path, "ticket", object(), player=PLAYER)
    room.publish("ready")
    assert '"player": "' + PLAYER + '"' in (tmp_path / "state.json").read_text()
