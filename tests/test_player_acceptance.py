"""Exercise the acceptance runner on loopback, with no systemd units, guest or GPU."""

import asyncio
import fcntl
import json
import logging
import os
import struct
from contextlib import AsyncExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import WSMsgType

from clients.native import protocol
from tools.launcher import accounts_fixture as fx
from tools.launcher import capacity_host, device_grants, keyring_fixture, player_desktops, player_trial
from tools.launcher import player_acceptance as trial


@pytest.fixture
def guarded(tmp_path, monkeypatch):
    lock = tmp_path / "trial.lock"
    lock.write_text("existing")

    def held():
        with lock.open() as handle, pytest.raises(BlockingIOError):
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

    monkeypatch.setattr(player_trial.vm_demo, "check_idle", held)
    monkeypatch.setattr(capacity_host, "cpu", lambda: (0, 1))
    monkeypatch.setattr(capacity_host, "host_sample", lambda: ({"load1": 1}, set()))
    monkeypatch.setattr(capacity_host, "check", lambda host, idle: held())
    monkeypatch.setattr(player_trial.time, "sleep", lambda seconds: None)
    prior_mask = os.umask(0o077)
    logging_level = logging.root.manager.disable
    try:
        yield lock, held
    finally:
        os.umask(prior_mask)
        logging.disable(logging_level)
    with lock.open() as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    assert lock.read_text() == "existing"


@pytest.mark.parametrize(
    "case", ["ordinary", "profiles", "devices", "desktops", "operator", "audio", "failure"]
)
def test_acceptance_locks_through_cleanup_and_reports_no_private_error(guarded, monkeypatch, capsys, case):
    lock, held = guarded
    cleaned, idle_after = [], []

    def idle():
        held()
        idle_after.append(bool(cleaned))

    monkeypatch.setattr(player_trial.vm_demo, "check_idle", idle)

    async def run(*args):
        held()
        try:
            raise ValueError("secret from a browser or worker")
        finally:
            held()
            cleaned.append(args)

    for name in ("browsers", "devices", "desktops", "operator", "audio", "failure"):
        monkeypatch.setattr(trial, name, run)
    assert trial.main([case, "--lock", str(lock)]) == 1
    out, err = capsys.readouterr()
    assert "secret" not in out + err and json.loads(out)["error"] == "ValueError"
    assert cleaned == [
        () if case in ("devices", "desktops", "operator", "audio", "failure") else (case == "profiles",)
    ]
    assert idle_after[0] is False and idle_after[-1] is True


def test_never_runs_without_the_coordination_file_or_when_busy(guarded, monkeypatch, capsys):
    lock, _ = guarded
    exercise = AsyncMock()
    monkeypatch.setattr(trial, "exercise", exercise)
    with pytest.raises(SystemExit):
        trial.main(["devices"])
    args = ["devices", "--lock", str(lock)]
    for wait in ("-1", "301"):
        with pytest.raises(SystemExit):
            trial.main([*args, "--wait", wait])
    with lock.open() as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert trial.main(args) == 2
    missing = lock.with_name("missing")
    assert trial.main(["devices", "--lock", str(missing)]) == 1 and not missing.exists()
    assert str(lock.parent) not in capsys.readouterr().out
    exercise.assert_not_awaited()


class Socket:
    def __init__(self):
        self.queue = asyncio.Queue()
        self.sent = []

    def send(self, data, kind=WSMsgType.BINARY):
        self.queue.put_nowait(SimpleNamespace(type=kind, data=data))

    async def receive(self):
        return await self.queue.get()

    async def send_json(self, value):
        self.sent.append(value)

    async def close(self):
        self.send(1000, WSMsgType.CLOSE)


async def test_wire_observer_requires_real_acknowledgement_and_rejects_unexpected_sound():
    ws = Socket()
    viewer = trial.Viewer(ws, "trial", trial.FLIGHT)
    try:
        ws.send(struct.pack("<BI", 8, 1) + protocol.HUD.pack(7, 0, 0, 0, 0, 65, 0) + b"frame")
        await viewer.key("KeyA", True, 7, 1)
        assert ws.sent == [["key", "KeyA", True, 7], ["ack", 1]]
        ws.send(b"\x02\0" + bytes(1920))
        with pytest.raises(protocol.ProtocolError):
            await viewer.more(1)
    finally:
        await viewer.close()


async def test_wire_observer_distinguishes_silence_signal_and_wrong_close_code():
    ws = Socket()
    viewer = trial.Viewer(ws, "trial", trial.RANGE)
    try:
        ws.send(b"\x02\0" + bytes(1920))
        ws.send(b"\x02\0" + bytes(1919) + b"\x01")
        ws.send(struct.pack("<BI", 1, 1) + b"frame")
        await viewer.more(1)
        assert viewer.audio == 1 and viewer.frames == 1
        ws.send(1000, WSMsgType.CLOSE)
        with pytest.raises(RuntimeError, match="wrong stream close"):
            await viewer.lost(4401)
    finally:
        await viewer.close()


async def test_two_real_desktop_grants_return_to_their_own_disposable_libraries(monkeypatch):
    # Only the polling interval and game VM are simulated in this check.
    monkeypatch.setattr(device_grants.Authorization, "INTERVAL", 0)
    async with fx.stack(b"frame", native_pairing=True) as stack, AsyncExitStack() as cleanup:
        first = await cleanup.enter_async_context(fx.Browser(stack))
        second = await cleanup.enter_async_context(fx.Browser(stack))
        a = await trial.private_signin(first, "alice", trial.FLIGHT)
        b = await trial.private_signin(second, "bob", trial.FLIGHT)
        alice, bob = await asyncio.gather(
            trial.desktop_client(cleanup, first, a), trial.desktop_client(cleanup, second, b)
        )
        assert a.player != b.player and alice.me["name"] == "Alice" and bob.me["name"] == "Bob"
        assert (await trial.selected(alice)).entry["phase"] == "off"
        assert (await trial.selected(bob)).entry["phase"] == "off"
        await alice.favorite(trial.FLIGHT, True)
        assert (await alice.library())["favorites"] == [trial.FLIGHT]
        assert (await bob.library())["favorites"] == []
        await stack.stop()
        await stack.start()
        assert (await alice.library())["favorites"] == [trial.FLIGHT]
        assert (await bob.library())["favorites"] == []
        assert len(stack.provider.issued) == 2


@pytest.mark.parametrize(
    "mismatch", ["profile", "player", "name", "shared", "point", "network", "idle", "none"]
)
async def test_fault_injection_requires_ownership_of_exactly_one_isolated_guest(mismatch):
    profile = SimpleNamespace(player="alice")
    state = {"phase": "playing"}
    vm = SimpleNamespace(player="alice", profile=profile, state=lambda: state)
    network = {"internet": False}
    engine = SimpleNamespace(
        machines={"guest"},
        points=set(),
        validate_ownership=AsyncMock(return_value=network),
        api=AsyncMock(),
    )
    machine = SimpleNamespace(engine=engine, vm="guest", profile=profile)
    match mismatch:
        case "profile":
            vm.profile = SimpleNamespace(player="alice")
        case "player":
            vm.player = "bob"
        case "name":
            machine.vm = "other"
        case "shared":
            engine.machines.add("second")
        case "point":
            engine.points.add("reusable")
        case "network":
            network["internet"] = True
        case "idle":
            state["phase"] = "paused"
        case "none":
            await trial.lose_guest(machine, vm)
            engine.validate_ownership.assert_awaited_once()
            engine.api.assert_awaited_once_with("machines/guest/force-stop", {})
            return
    with pytest.raises(RuntimeError):
        await trial.lose_guest(machine, vm)
    engine.api.assert_not_awaited()


def test_detect_changed_builder_or_shader_data_without_opening_it(tmp_path, monkeypatch):
    point, shaders = tmp_path / "builder", tmp_path / "shaders"
    monkeypatch.setattr(trial.flight_cache, "ROOT", point)
    monkeypatch.setattr(trial.flight_shared.STORE, "root", shaders)
    assert trial.builder_stamps() == {}
    point.mkdir()
    shaders.mkdir()
    (point / "ram.raw").write_bytes(b"snapshot")
    (shaders / "driver.tar").touch()
    # A pipe would hang a content reader.
    os.mkfifo(point / "sentinel")
    first = trial.builder_stamps()
    assert len(first) == 5 and trial.builder_stamps() == first
    (point / "ram.raw").write_bytes(b"unexpected change")
    second = trial.builder_stamps()
    assert second != first
    (shaders / "driver.tar").unlink()
    assert trial.builder_stamps() != second
    other = tmp_path / "other"
    other.mkdir()
    shaders.rmdir()
    shaders.symlink_to(other)
    with pytest.raises(RuntimeError, match="builder"):
        trial.builder_stamps()


@pytest.mark.parametrize("case", trial.BUILDERS)
async def test_clean_preparation_cannot_reuse_or_redirect_an_existing_store(case, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    game = tmp_path / ".build/slipstream"
    game.mkdir(parents=True)
    store = trial.flight_shared.STORE
    checkpoint = trial.flight_cache
    shader = case == "prepare-shaders"
    path = game / ("community" if shader else "clean-start")
    submitted = []
    build = AsyncMock(return_value={"effects": ["aurora"]})
    monkeypatch.setattr(store, "build", build)
    monkeypatch.setattr(store, "submit", submitted.append)
    monkeypatch.setattr(store, "status", lambda: {"waiting": []})
    monkeypatch.setattr(checkpoint, "build", build)
    monkeypatch.setattr(checkpoint, "current", lambda: object())
    target = (store, "root") if shader else (checkpoint, "ROOT")
    monkeypatch.setattr(*target, tmp_path / "elsewhere")
    with pytest.raises(RuntimeError, match="location"):
        await trial.exercise(case)
    monkeypatch.setattr(*target, path)
    path.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(FileExistsError):
        await trial.exercise(case)
    path.unlink()
    game.rmdir()
    other = tmp_path / "elsewhere"
    other.mkdir()
    game.symlink_to(other)
    with pytest.raises(RuntimeError, match="redirected"):
        await trial.exercise(case)
    game.unlink()
    game.mkdir()
    build.assert_not_awaited()
    assert submitted == []
    assert (await trial.exercise(case))["builder_ms"] >= 0
    assert path.is_dir() and path.stat().st_mode & 0o077 == 0
    marker = path / "existing"
    marker.write_bytes(b"preserve")
    with pytest.raises(FileExistsError):
        await trial.exercise(case)
    assert marker.read_bytes() == b"preserve"
    build.assert_awaited_once_with()
    assert submitted == ([1] if shader else [])


@pytest.mark.parametrize("result", ["accepted", "refused", "wrong-flight"])
async def test_in_place_save_compares_every_byte_of_the_paused_export(monkeypatch, result):
    expected = b"a" * 64
    vm = SimpleNamespace(
        state=lambda: {"phase": "paused", "park": "pause"},
        saves=SimpleNamespace(
            load=lambda revision: expected if result == "accepted" else b"b" + expected[1:]
        ),
    )
    progress = {"status": "saved", "revision": "revision"}
    status = 409 if result == "refused" else 200
    client = SimpleNamespace(
        api=AsyncMock(return_value=(status, {"standby": {trial.FLIGHT: {"progress": progress}}}))
    )
    monkeypatch.setattr(trial.saves, "export", AsyncMock(return_value=expected))
    if result == "accepted":
        assert await trial.save_paused(client, vm, "game") == ("revision", expected)
    else:
        with pytest.raises(RuntimeError, match="save"):
            await trial.save_paused(client, vm, "game")
    client.api.assert_awaited_once_with("save", {"sid": "game", "park": "pause", "revision": ""})


async def test_operator_changes_one_player_without_touching_the_other(monkeypatch, capsys):
    monkeypatch.setattr(device_grants.Authorization, "INTERVAL", 0)
    async with fx.stack(b"frame", native_pairing=True) as s, AsyncExitStack() as cleanup:
        host = trial.TrialOperator(s)
        alice, a = await host.join(cleanup, "alice")
        bob, b = await host.join(cleanup, "bob")
        _, state, peer = await bob.launch("slipstream")
        try:
            assert await fx.frame(peer)
            await host.replace_grant(alice, a)
            await host.lost_start(cleanup, alice, a)
            assert await fx.frame(peer)
            assert state["session"]["sid"] == (await bob.library())[1]["session"]["sid"]
            assert len(json.loads(host.command("devices", a.player))) == 1
            assert not a.directory.exists() and b.directory.exists()
            assert not list(s.folder.glob("*.invite"))
            assert capsys.readouterr() == ("", "")
        finally:
            await peer.close()


async def test_desktop_fixtures_reject_the_host_home_redirects_and_public_directories(
    tmp_path, monkeypatch
):
    active = tmp_path / "active"
    active.mkdir(mode=0o700)
    alias = tmp_path / "alias"
    alias.symlink_to(active)
    public = tmp_path / "public"
    public.mkdir()
    public.chmod(0o755)
    monkeypatch.setenv("HOME", str(active))
    spawn = AsyncMock()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    for home in [active, alias, alias / "another", public]:
        with pytest.raises((PermissionError, ValueError)):
            async with keyring_fixture.client(home, "unused", window=True):
                pytest.fail("Opened a non-disposable keyring")
    spawn.assert_not_called()
    assert not list(active.iterdir())


def test_window_uses_only_private_display_bus_home_and_software_rendering(tmp_path, monkeypatch):
    for name in ("DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "GNOME_KEYRING_CONTROL", "XAUTHORITY", "HOME"):
        monkeypatch.setenv(name, "host-setting")
    env = keyring_fixture.environment(tmp_path, window=True)
    assert "host-setting" not in env.values()
    assert env["HOME"] == env["TMPDIR"] == env["XDG_RUNTIME_DIR"] == str(tmp_path)
    assert env["XDG_DATA_HOME"] == str(tmp_path / "data")
    assert env["XDG_CONFIG_HOME"] == str(tmp_path / ".config")
    assert env["LIBGL_ALWAYS_SOFTWARE"] == "1" and env["SDL_AUDIODRIVER"] == "dummy"
    assert env["CUDA_VISIBLE_DEVICES"] == ""


async def test_window_protocol_rejects_unexpected_messages_without_echoing_them(tmp_path, capsys):
    client = player_desktops.Desktop(None, tmp_path, "alice", False)
    stdout = asyncio.StreamReader()
    client.process = SimpleNamespace(stdout=stdout)
    stdout.feed_data(b"library 0\nsecret 123\nplay secret\n")
    stdout.feed_eof()
    assert await client.expect("library") == 0
    for _ in range(3):
        with pytest.raises(RuntimeError) as error:
            await client.expect("play")
        assert "secret" not in str(error.value)
    assert capsys.readouterr() == ("", "")


def test_simulated_desktop_detects_mixed_inputs_and_missing_key_release():
    inputs = [["key", "KeyD", True, 1]]
    room = SimpleNamespace(machine=SimpleNamespace(inputs=inputs))
    stack = SimpleNamespace(rooms={("bob", "slipstream"): (room, None)})
    bob = SimpleNamespace(stack=stack, player="bob")
    player_desktops.input_only(bob, "KeyD")
    with pytest.raises(AssertionError):
        player_desktops.input_only(bob, "KeyD", released=True)
    inputs.append(["key", "KeyD", False, 2])
    player_desktops.input_only(bob, "KeyD", released=True)
    inputs.append(["key", "KeyA", True, 3])
    with pytest.raises(AssertionError):
        player_desktops.input_only(bob, "KeyD")
