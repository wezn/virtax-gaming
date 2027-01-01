"""No hardware, external signals, real players or live services."""

import asyncio
import os
import signal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from tools.launcher import capacity_fault as faults
from tools.launcher import capacity_host as host
from tools.launcher import vm_capacity
from tools.launcher.capacity import PROFILES, curve, simulate


def test_faults_do_not_count_as_players():
    flags = ["--hardware", "--lock", "lock", "--out", "result"]
    pair = ["--players", "2"]
    fault = ["--fault", "guest"]
    assert vm_capacity.arguments([*flags, *pair, *fault]).fault == "guest"
    for args in (
        pair,
        flags,
        [*flags, *pair, "--previous", "prior"],
        [*flags, *pair, "--pause-expiry"],
        [*flags, *pair, "--compute-only"],
    ):
        with pytest.raises(SystemExit):
            vm_capacity.arguments([*args, *fault])
    with pytest.raises(ValueError, match="matched hardware"):
        curve(PROFILES["range60"], [{"source": "isolation"}])


@pytest.fixture
def pair(tmp_path):
    unit = "virtax-range-test-a012345678"
    target = tmp_path / (unit + ".service")
    peer = tmp_path / "virtax-range-test-a087654321.service"
    target.mkdir()
    peer.mkdir()
    victim = SimpleNamespace(
        unit=unit,
        game="range",
        player=None,
        directory=faults.vm_demo.RUNTIME / unit,
        owner_pid=os.getpid(),
        state=lambda: {"phase": "playing", "session": {"sid": "one"}},
    )
    monitor = SimpleNamespace(
        groups=[target, peer],
        units={unit, peer.stem},
        instances={target: {10}, peer: {20}},
        encoders={target: {11}, peer: {21}},
        retiring=set(),
    )
    return victim, monitor


@pytest.mark.parametrize("mode, expected", [("encoder", 11), ("guest", 10)])
def test_only_pinned_disposable_tasks_can_be_interrupted(monkeypatch, pair, mode, expected):
    vm, monitor = pair
    before = Mock(return_value=13)
    send, close = Mock(), Mock()
    monkeypatch.setattr(
        faults, "os", SimpleNamespace(geteuid=lambda: 1, getpid=os.getpid, pidfd_open=before, close=close)
    )
    monkeypatch.setattr(signal, "pidfd_send_signal", send)
    processes = Mock(return_value={expected})
    monkeypatch.setattr(host, "processes", processes)
    for wrong in ["wrong", None]:
        with pytest.raises(host.Refused):
            faults.interrupt(vm, monitor, wrong, mode)
    for attribute, invalid in [
        ("unit", "virtax-range"),
        ("owner_pid", 1),
        ("directory", monitor.groups[0]),
        ("game", "slipstream"),
        ("player", "u0123456789ab"),
        ("unit", "virtax-player-u0123456789ab-range"),
    ]:
        with monkeypatch.context() as local:
            local.setattr(vm, attribute, invalid)
            with pytest.raises(host.Refused):
                faults.interrupt(vm, monitor, "one", mode)
    with pytest.raises(host.Refused):
        faults.interrupt(vm, monitor, "one", "shell")
    before.assert_not_called()
    processes.side_effect = [{expected}, {expected + 1}]
    with pytest.raises(host.Refused):
        faults.interrupt(vm, monitor, "one", mode)
    close.assert_called_once_with(13)
    send.assert_not_called()
    processes.side_effect = None
    close.reset_mock()
    faults.interrupt(vm, monitor, "one", mode)
    before.assert_called_with(expected)
    processes.assert_called_with(monitor.groups[0], faults.TARGETS[mode])
    send.assert_called_once_with(13, signal.SIGTERM)
    close.assert_called_once_with(13)


@pytest.mark.parametrize("fault", ["viewer", "encoder", "guest"])
@pytest.mark.parametrize(
    "outcome",
    [
        "pass",
        "frozen",
        "changed",
        "restarted",
        "silent",
        "stale",
        "crossed",
        "flight",
        "flight leak",
        "flight late leak",
    ],
)
async def test_survivor_keeps_its_own_vm_encoder_and_responses(pair, monkeypatch, fault, outcome):
    vm, monitor = pair
    flight = outcome.startswith("flight")
    profile = PROFILES["slipstream60" if flight else "range60"]
    data = simulate(profile, 1)
    data.update(audioPackets=0 if outcome == "silent" else 9, motion=1000, buttons=40)
    if flight:
        data.update(audioPackets=int(outcome == "flight late leak"), motion=80, buttons=0)
    if outcome == "frozen":
        data["frames"] = data["frames"][:50]
    release = asyncio.Event()

    async def evaluate(_script, args):
        assert args["schedule"] == faults.schedule(1)
        await release.wait()
        return data

    def stop(*args):
        if outcome == "stale":
            release.set()
            return
        if fault == "viewer":
            vm.state = lambda: {"phase": "paused", "session": {"sid": "one"}}
        else:
            assert args == (vm, monitor, "one", fault)
            vm.state = lambda: {"phase": "off", "session": None}
        release.set()

    async def interrupt(*args):
        stop(*args)

    first, second = (
        SimpleNamespace(close=AsyncMock(side_effect=stop)),
        SimpleNamespace(evaluate=evaluate, close=AsyncMock()),
    )
    monkeypatch.setattr(faults, "first_shot", AsyncMock(return_value=((2, 3), (11, 3))))
    monkeypatch.setattr(
        faults, "audio_counts", AsyncMock(return_value=(12 if outcome == "crossed" else 11, 12))
    )
    if flight:
        monkeypatch.setattr(
            faults, "audio_counts", AsyncMock(return_value=(int(outcome == "flight leak"), 0))
        )
    monkeypatch.setattr(faults, "interrupt", stop)

    def processes(group, name):
        if group == monitor.groups[1]:
            return {20}
        if name == "virtax-vmm" and fault == "viewer":
            return {10}
        return {11} if outcome == "stale" and fault == "encoder" else set()

    monkeypatch.setattr(host, "processes", processes)
    monkeypatch.setattr(host, "video_process", lambda group, _: {22 if outcome == "restarted" else 21})
    monkeypatch.setattr(faults.vm_demo, "wait_for", AsyncMock())
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(asyncio, "to_thread", lambda fn, *args: interrupt(*args))
    peer = SimpleNamespace(
        state=lambda: {"phase": "playing", "session": {"sid": "new" if outcome == "changed" else "two"}}
    )
    coro = faults.exercise(
        fault, profile, [(None, vm), (None, peer)], [(first, []), (second, [])], ["one", "two"], monitor
    )
    if outcome in ("crossed", "flight leak"):
        with pytest.raises(host.Refused, match="audio"):
            await coro
        assert not release.is_set()
        return
    result = await coro
    assert result["confirmed"] == (outcome != "stale")
    assert result["capacity"] is None
    if flight:
        assert result["passed"] == result["isolated_audio"] == (outcome == "flight")
        assert result["audio_packets"] == [[0, 0]]
        faults.first_shot.assert_not_awaited()
        second.close.assert_awaited_once()
        return
    assert result["isolated_audio"] == (outcome != "silent")
    assert result["audio_packets"] == [[9, 0], [0, 9]]
    assert result["survivor"]["motion"] == 1000 and result["survivor"]["buttons"] == 40
    assert result["passed"] == (outcome == "pass")
    assert result["survivor"]["seat"] == 1
    assert result["survivor"]["audioPackets"] == data["audioPackets"]
    if outcome in ("changed", "restarted"):
        assert "peer VM, encoder or session changed" in result["survivor"]["failures"]
    if outcome == "silent":
        assert "missing peer audio" in result["survivor"]["failures"]
    second.close.assert_awaited_once()


@pytest.mark.parametrize("after", [(13, 4), (13, 13), (4, 13), (4, 4)])
async def test_a_center_shot_breaks_silence_only_on_its_own_viewer(monkeypatch, after):
    first = SimpleNamespace(
        evaluate=AsyncMock(side_effect=[4, None, after[0]]), wait_for_function=AsyncMock()
    )
    second = SimpleNamespace(evaluate=AsyncMock(side_effect=[4, after[1]]))
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    if after == (13, 4):
        assert await faults.first_shot(first, second) == ((4, 4), after)
    else:
        with pytest.raises(host.Refused, match="audio"):
            await faults.first_shot(first, second)
    first.evaluate.assert_any_await("capacityShot()")
    assert all(c.args == ("capacityAudioCount()",) for c in second.evaluate.await_args_list)


@pytest.mark.parametrize(
    "case", ["gone", "retiring", "counter", "peer", "scope", "foreign", "pressure", "race"]
)
def test_only_a_retired_service_may_disappear(tmp_path, monkeypatch, pair, case):
    _, pair_monitor = pair
    scope = tmp_path / "scope"
    scope.mkdir()
    monitor = host.Monitor(scope, pair_monitor.units)
    monitor.groups = pair_monitor.groups
    victim, peer = monitor.groups
    monitor.baseline = set()
    monitor.retiring.add(victim)
    for group, pid in ((scope, 1), (victim, 2), (peer, 3)):
        (group / "cgroup.procs").write_text(str(pid))

    def remove(group):
        (group / "cgroup.procs").unlink()
        group.rmdir()

    if case in ("gone", "foreign", "scope", "peer"):
        remove(victim)
    if case in ("scope", "peer"):
        remove(scope if case == "scope" else peer)

    def usage(group):
        if group == victim:
            if case == "pressure":
                raise host.Refused("unit memory pressure")
            if case == "race":
                remove(victim)
            if case in ("counter", "race"):
                raise FileNotFoundError
        return {"service": group.name}

    context = {1, 3}
    if case in ("retiring", "foreign", "race"):
        context.add(2)
    monkeypatch.setattr(host, "host_sample", lambda: ({}, context))
    monkeypatch.setattr(host, "group_usage", usage)
    monkeypatch.setattr(host, "check", Mock())
    if case in ("retiring", "gone"):
        monitor._read(False, False, set)
        assert [u["service"] for u in monitor.samples[-1]["groups"]] == [
            g.name for g in (scope, victim, peer) if g.exists()
        ]
    else:
        expected = FileNotFoundError if case in ("counter", "scope", "peer") else host.Refused
        with pytest.raises(expected):
            monitor._read(False, False, set)
        assert not monitor.samples
