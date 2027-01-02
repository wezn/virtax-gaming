"""Exercise trial cleanup and load refusal with local files and fake host counters."""

import asyncio
import fcntl
from types import SimpleNamespace

import pytest

from . import trial, vm_benchmark
from .access import Refused


@pytest.fixture
def gate(tmp_path, monkeypatch):
    path = tmp_path / "coordination"
    path.write_bytes(b"leave intact")

    def locked():
        with path.open() as reader, pytest.raises(BlockingIOError):
            fcntl.flock(reader, fcntl.LOCK_EX | fcntl.LOCK_NB)

    counts = iter(((100, 1000), (120, 1200)))
    monkeypatch.setattr(trial.vm_demo, "check_idle", locked)
    monkeypatch.setattr(trial.host, "cpu", lambda: next(counts, (120, 1200)))
    monkeypatch.setattr(trial.host, "host_sample", lambda: ({"gpu_pct": 2}, set()))
    return path, locked


@pytest.mark.parametrize("wait", [0, 1])
async def test_load_check_before_work_cleanup_before_unlock(gate, monkeypatch, wait):
    path, locked = gate
    inode = path.stat().st_ino
    events = []

    def check(data, *, idle):
        locked()
        assert idle and data == {"gpu_pct": 2, "cpu_pct": 10}
        events.append("admitted")

    async def measure(*_):
        try:
            locked()
            events.append("playing")
            raise TimeoutError
        finally:
            await asyncio.sleep(0)
            locked()
            events.append("released")

    monkeypatch.setattr(trial.host, "check", check)
    monkeypatch.setattr(vm_benchmark, "measure", measure)
    with pytest.raises(TimeoutError):
        await vm_benchmark.trial({}, False, path, wait=wait)
    with path.open() as reader:
        fcntl.flock(reader, fcntl.LOCK_EX | fcntl.LOCK_NB)
    assert inode == path.stat().st_ino and path.read_bytes() == b"leave intact"
    assert events == ["admitted", "playing", "released"]


async def test_busy_lock_load_and_absent_file_do_not_start(gate, monkeypatch):
    path, locked = gate

    def refuse(*_, **kwargs):
        locked()
        raise trial.host.Refused("busy")

    monkeypatch.setattr(trial.host, "check", refuse)
    with path.open() as reader:
        fcntl.flock(reader, fcntl.LOCK_EX)
        with pytest.raises(trial.host.Refused, match="hardware in use"):
            async with trial.hardware(path):
                pytest.fail()
    with pytest.raises(trial.host.Refused, match="busy"):
        async with trial.hardware(path):
            pytest.fail()
    missing = path.with_name("missing")
    with pytest.raises(FileNotFoundError):
        async with trial.hardware(missing):
            pytest.fail()
    assert not missing.exists()


async def test_cancellation_during_cleanup():
    start = asyncio.Event()
    proceed = asyncio.Event()
    result = []

    async def cleanup():
        start.set()
        await proceed.wait()
        result.append("complete")

    task = asyncio.create_task(trial.finish(cleanup()))
    await start.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    proceed.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert result == ["complete"]


async def test_wrong_unit_never_cleaned():
    vm = SimpleNamespace(unit="not-owned", game="range")
    with pytest.raises(trial.host.Refused):
        await vm_benchmark.release_player(vm, "u000000000000")


@pytest.mark.parametrize(
    "args", [[], ["--samples", "3"], ["--rounds", "9"], ["--wait", "901"], ["--login", "--rounds", "2"]]
)
def test_bounded_cli(args):
    base = ["--lock", "test", "--out", "new"] if args else []
    with pytest.raises(SystemExit):
        vm_benchmark.arguments([*base, *args])


async def test_invitation_scope_and_signout_without_starting_a_vm(tmp_path, monkeypatch):
    from tools.launcher import standby

    from .access import Access, Gateway
    from .fixtures import authorized

    async def login(stack, game):
        return await authorized(stack, "alice", games=[game])

    async def unexpected(*_, **kwargs):
        pytest.fail("An offline invitation must never start or stop a unit")

    monkeypatch.setattr(standby, "RUNTIME", tmp_path)
    monkeypatch.setattr(trial.vm_demo, "check_idle", lambda: None)
    monkeypatch.setattr(standby.Standby, "enable", unexpected)
    monkeypatch.setattr(vm_benchmark.browser_fixture, "player", login)
    monkeypatch.setattr(vm_benchmark.server, "prerequisites", lambda *_: {})
    async with vm_benchmark.invited("slipstream") as (vm, private):
        assert vm.directory.parent == tmp_path
        assert vm.state()["phase"] == "off"
        async with Gateway(Access(**private["player"]), ca=private["ca"]) as api:
            assert list(await api.games("av1", 60, "balanced")) == ["slipstream"]
        # The real VM would have published this owner. Exercise the same
        # sign-out check and cleanup path without creating a system unit.
        monkeypatch.setattr(vm, "state", lambda: dict(player=vm.player, phase="off", session=None))
    assert not any(tmp_path.iterdir())


@pytest.mark.parametrize("change", [dict(virtual=False), dict(app="range"), dict(fps=30), dict(height=360)])
def test_session_must_match_requested_vm(change):
    game = dict(game="slipstream", height=1080, fps=60)
    state = dict(virtual=True, app="slipstream", height=1080, fps=60)
    vm = SimpleNamespace(state=lambda: {"session": state})
    vm_benchmark.active(vm, game)
    state.update(change)
    with pytest.raises(vm_benchmark.Invalid):
        vm_benchmark.active(vm, game)


def test_series_rejects_unmatched_clients_or_host():
    settings = dict(
        client="chromium",
        renderer="canvas",
        backend="WebCodecs",
        chromium="1",
        idle={"driver": "1"},
        start="boot",
    )
    builds = {"launcher": "a", "client": "b", "worker_head": "c"}
    report = {"builds": builds, "runs": [settings]}
    vm_benchmark.check_match(builds, report, dict(settings))
    vm_benchmark.check_match(builds, report, {**settings, "client": "native", "renderer": "surface"})
    for change in (
        dict(start="restored"),
        dict(renderer="other"),
        dict(backend="other"),
        dict(chromium="2"),
        dict(idle={"driver": "2"}),
    ):
        with pytest.raises(vm_benchmark.Invalid):
            vm_benchmark.check_match(builds, report, {**settings, **change})
    for name in builds:
        with pytest.raises(vm_benchmark.Invalid):
            vm_benchmark.check_match({**builds, name: "changed"}, report, settings)


@pytest.mark.parametrize(
    "name", ["virtax-range", "virtax-win-app", "virtax-player-other", "virtax-range-test-a"]
)
async def test_watch_stops_only_our_work_when_someone_arrives(name, tmp_path, monkeypatch):
    monkeypatch.setattr(trial.vm_demo, "RUNTIME", tmp_path)
    monkeypatch.setattr(trial.vm_demo, "PLAY", tmp_path)
    ours = SimpleNamespace(unit="virtax-player-u000000000000-range")
    (tmp_path / ours.unit).mkdir()
    stopped = asyncio.Event()

    async def spare_time(tasks, **kwargs):
        await asyncio.sleep(0)
        assert kwargs == {"timeout": 1}
        (tmp_path / name).mkdir()
        return set(), tasks

    async def work():
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(asyncio, "wait", spare_time)
    with pytest.raises(trial.host.Refused, match="another game"):
        await trial.supervise(ours, work)
    assert stopped.is_set()
    assert (tmp_path / name).is_dir()


async def test_desktop_arrived_while_login_was_open(tmp_path, monkeypatch):
    monkeypatch.setattr(trial.vm_demo, "RUNTIME", tmp_path)
    monkeypatch.setattr(trial.vm_demo, "PLAY", tmp_path)
    (tmp_path / "current.json").touch()
    with pytest.raises(trial.host.Refused, match="another game"):
        await trial.supervise(SimpleNamespace(unit="ours"), lambda: pytest.fail("should not start"))


async def test_trial_order_and_partial_reports(tmp_path, monkeypatch):
    import io
    import json

    report = io.StringIO()
    args = vm_benchmark.arguments(
        ["--lock", str(tmp_path / "lock"), "--out", "new", "--rounds", "3", "--game", "range"]
    )
    observed = []

    async def measure(config, login, lock, wait):
        assert config["height"] == 1080 and not login
        if observed:
            saved = json.loads(report.getvalue())
            assert not saved["complete"] and len(saved["runs"]) == len(observed)
        observed.append(config["client"])
        return {
            "client": config["client"],
            "frames": 4,
            "fps": 60,
            "idle": {"driver": "1"},
            "start": "boot",
        }

    monkeypatch.setattr(vm_benchmark, "trial", measure)
    monkeypatch.setattr(vm_benchmark, "builds", lambda game: {"test": game})
    monkeypatch.setattr(vm_benchmark, "summary", lambda runs: {"count": len(runs)})
    await vm_benchmark.run(args, report)
    saved = json.loads(report.getvalue())
    assert saved["complete"] and saved["expected_runs"] == 6
    assert saved["target_mbps"] == 18
    assert observed == ["native", "chromium", "chromium", "native", "native", "chromium"]


def test_say_which_browser_part_is_missing(tmp_path, monkeypatch, capsys):
    async def unprepared(*_):
        raise Refused("Install the missing tool.")

    lock = tmp_path / "lock"
    lock.touch()
    monkeypatch.setattr("sys.argv", ["trial", "--lock", str(lock), "--out", str(tmp_path / "new")])
    monkeypatch.setattr(vm_benchmark, "run", unprepared)
    assert vm_benchmark.main() == 1
    assert capsys.readouterr().err == "Install the missing tool.\n"


def test_never_overwrite_lock_or_existing_report(tmp_path, monkeypatch):
    import sys

    lock = tmp_path / "lock"
    lock.write_bytes(b"original")
    other = tmp_path / "report"
    other.write_bytes(b"prior")
    monkeypatch.setattr(vm_benchmark, "private_process", lambda: None)
    for file in (lock, other):
        monkeypatch.setattr(sys, "argv", ["probe", "--lock", str(lock), "--out", str(file)])
        assert vm_benchmark.main() == 1
    assert lock.read_bytes() == b"original"
    assert other.read_bytes() == b"prior"


@pytest.mark.parametrize("login", [True, False])
async def test_guest_and_selected_settings_checked_even_with_healthy_viewer(gate, monkeypatch, login):
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock

    path, locked = gate
    config = dict(game="range", height=1080, fps=60, codec="av1")
    session = dict(
        app="range",
        height=1080,
        fps=60,
        virtual=True,
        machine={"start": "Copy-on-write disk · 2 shader hits"},
    )
    vm = SimpleNamespace(enable=AsyncMock(), state=lambda: {"session": session})
    settings = dict(codec="av1", fps=60, quality="balanced")
    calls = []

    @asynccontextmanager
    async def library(game):
        assert game == config["game"]
        locked()
        try:
            yield vm, {"transient": object()}
        finally:
            locked()
            calls.append("closed")

    async def viewer(job, *, transient):
        locked()
        assert transient and job == config
        await vm_benchmark.server.bridge(None, None, settings, vm_socket=None)
        return {"frames": 10}

    monkeypatch.setattr(trial.host, "check", lambda *a, **kw: None)
    monkeypatch.setattr(trial, "check_others", lambda vm: locked())
    monkeypatch.setattr(vm_benchmark, "invited" if login else "owner", library)
    monkeypatch.setattr(vm_benchmark.vm_demo, "wait_for", AsyncMock())
    monkeypatch.setattr(vm_benchmark.server, "bridge", AsyncMock())
    monkeypatch.setattr(vm_benchmark, "worker", viewer)
    monkeypatch.setattr(vm_benchmark, "score", lambda result, config: result)

    async with trial.hardware(path):
        assert await vm_benchmark.measure(config, login) == {"frames": 10, "start": "shared-disk"}
        assert vm.enable.await_count == int(not login)
        settings["quality"] = "high"
        with pytest.raises(vm_benchmark.Invalid, match="requested mode"):
            await vm_benchmark.measure(config, login)
        settings["quality"] = "balanced"
        session["machine"]["start"] = "unexpected"
        with pytest.raises(vm_benchmark.Invalid, match="startup path"):
            await vm_benchmark.measure(config, login)
    assert calls == ["closed"] * 3


async def test_transient_load_waits_outside_lock_and_rechecks_before_work(gate, monkeypatch):
    path, locked = gate
    calls = []
    waits = []
    exclusive = trial.host.exclusive

    def acquire(path, wait):
        waits.append(wait)
        return exclusive(path, wait)

    async def delay(seconds):
        if seconds == 5:
            with path.open() as reader:
                fcntl.flock(reader, fcntl.LOCK_EX | fcntl.LOCK_NB)
                calls.append("free")
        else:
            locked()

    def check(*_, **kwargs):
        locked()
        assert kwargs["idle"]
        calls.append("check")
        if len(calls) == 1:
            raise trial.host.Refused("CPU pressure")

    monkeypatch.setattr(trial.host, "exclusive", acquire)
    monkeypatch.setattr(trial.host, "check", check)
    monkeypatch.setattr(asyncio, "sleep", delay)
    async with trial.hardware(path, wait=30) as counters:
        locked()
        assert counters["load_retries"] == 1
        calls.append("trial")
    assert calls == ["check", "free", "check", "trial"]
    assert len(waits) == 2 and waits[0] == 30 and 0 < waits[1] <= 30


@pytest.mark.parametrize("reason,wait", [("thermal headroom", 30), ("CPU pressure", 1), ("GPU busy", 0)])
async def test_nontransient_or_short_wait_refuses_once(gate, monkeypatch, reason, wait):
    path, locked = gate
    checks = []

    def refuse(*_, **kwargs):
        locked()
        checks.append(kwargs["idle"])
        raise trial.host.Refused(reason)

    monkeypatch.setattr(trial.host, "check", refuse)
    with pytest.raises(trial.host.Refused, match=reason):
        async with trial.hardware(path, wait=wait):
            pytest.fail()
    assert checks == [True]


async def test_never_repeat_an_admitted_trial_or_wait_on_a_personal_game(gate, monkeypatch):
    path, locked = gate
    admitted = []

    def reject_game():
        locked()
        raise RuntimeError

    monkeypatch.setattr(trial.host, "check", lambda *_, **kwargs: locked())
    with pytest.raises(trial.host.Refused, match="GPU busy"):
        async with trial.hardware(path, wait=30):
            admitted.append(True)
            raise trial.host.Refused("GPU busy")
    assert admitted == [True]
    monkeypatch.setattr(trial.vm_demo, "check_idle", reject_game)
    with pytest.raises(trial.host.Refused, match="another game"):
        async with trial.hardware(path, wait=30):
            pytest.fail()


def test_detect_changed_checkpoint_disk_mode():
    game = dict(game="slipstream", height=1080, fps=60)
    details = {"start": "Clean graphics checkpoint"}
    session = dict(virtual=True, app="slipstream", height=1080, fps=60, machine=details)
    vm = SimpleNamespace(state=lambda: {"session": session})
    assert vm_benchmark.active(vm, game) == "restored"
    details["privateBoot"] = True
    assert vm_benchmark.active(vm, game) == "restored-private-boot"
