"""CPU-only tests for VM player accounting."""

import pytest

from tools.launcher.capacity import EDGES, PROFILES, cohort, percentile, score, simulate


@pytest.mark.parametrize("profile", PROFILES.values())
def test_fresh_frames_and_each_players_own_input(profile):
    seats = [score(profile, n, simulate(profile, n)) for n in range(3)]
    assert cohort(profile, seats)["passed"]
    assert all(s["responses"] == EDGES and s["distinct_fps"] == profile.fps for s in seats)
    with pytest.raises(ValueError):
        cohort(profile, [seats[0], seats[0]])
    # Another player's timings cannot substitute for these responses.
    assert "input schedule" in score(profile, 1, simulate(profile))["failures"]


def test_repeated_frames_and_stalled_tail_count_against_worst_player():
    p = PROFILES["range60"]
    data = simulate(p, 1)
    # One good player cannot offset a second player showing stale video.
    data["frames"] = data["frames"][:-60]
    frame = data["frames"][-1]
    data["frames"].extend([[frame[0] + i * 1000 / 60, *frame[1:]] for i in range(1, 61)])
    result = score(p, 1, data)
    assert result["draws"] == 1200 and result["repeats"] == 60 and result["distinct_fps"] == 57
    assert "distinct fps" not in result["failures"]  # exactly 95%
    assert "input response" in result["failures"]
    data["frames"] = data["frames"][:-61]
    result = score(p, 1, data)
    assert "distinct fps" in result["failures"]
    assert result["gap_max_ms"] > 1000
    summary = cohort(p, [score(p, 0, simulate(p)), result])
    assert not summary["passed"] and summary["minimum_fps"] == result["distinct_fps"]


@pytest.mark.parametrize("field", ["changes", "reconnects", "errors", "native_av1", "request"])
def test_reject_adjustments_even_if_every_draw_looks_good(field):
    p = PROFILES["range120"]
    data = simulate(p)
    data[field] = {"quality": "economy"} if field == "request" else not data[field]
    assert score(p, 0, data)["failures"]


def test_ack_must_be_paired_with_the_changed_decoded_picture():
    p = PROFILES["slipstream60"]
    data = simulate(p)
    for frame in data["frames"]:
        frame[3] = 0
    result = score(p, 0, data)
    assert result["responses"] == 0 and result["input_p95_ms"] is None
    assert result["failures"] == ["input response"]


def test_nearest_rank_and_no_rounding_a_player_into_a_pass():
    assert percentile([1] * 19 + [999]) == 1
    p = PROFILES["range120"]
    data = simulate(p)
    for frame in data["frames"]:
        frame[0] += 22
    data["frames"] = data["frames"][:-3]
    result = score(p, 0, data)
    assert result["failures"] == ["input p95"]
    assert result["input_p95_ms"] > 40


@pytest.mark.parametrize("serial", [None, 250])
def test_missing_or_backward_markers_are_not_real_frames(serial):
    p = PROFILES["range60"]
    data = simulate(p)
    data["frames"][10][1] = serial
    assert "frame evidence" in score(p, 0, data)["failures"]


def test_exclusive_checks_idle_inside_existing_lock_and_releases_on_error(tmp_path, monkeypatch):
    import fcntl

    from tools.launcher import capacity_host as host

    path = tmp_path / "operator"
    with pytest.raises(FileNotFoundError), host.exclusive(path):
        pytest.fail()
    path.write_text("unchanged")
    inode = path.stat().st_ino
    with path.open() as contender:

        def busy():
            with pytest.raises(BlockingIOError):
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
            raise RuntimeError("busy")

        monkeypatch.setattr(host.vm_demo, "check_idle", busy)
        with pytest.raises(host.Refused, match="reservation"), host.exclusive(path):
            pytest.fail()
        fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(host.Refused, match="in use"), host.exclusive(path):
            pytest.fail()
    assert path.read_text() == "unchanged" and path.stat().st_ino == inode


def test_host_limits_are_stricter_before_admission(monkeypatch):
    from tools.launcher import capacity_host as host

    monkeypatch.setattr(host.os, "sched_getaffinity", lambda _: set(range(20)))
    sample = dict(
        available_mib=42000,
        shm_free_mib=24000,
        disk_free_mib=90000,
        gpu_c=54,
        zone_c=62,
        load1=3,
        gpu_pct=0,
        encoder_pct=0,
        decoder_pct=0,
        sessions=0,
        io_psi=0,
        memory_psi=0,
        cpu_psi=1,
        cpu_pct=10,
    )
    host.check(sample, idle=True)
    for field, level in [
        ("gpu_c", 75),
        ("zone_c", 85),
        ("cpu_pct", 90),
        ("cpu_psi", 26),
        ("io_psi", 7),
        ("memory_psi", 1),
        ("available_mib", 32000),
        ("shm_free_mib", 12),
        ("disk_free_mib", 9000),
    ]:
        with pytest.raises(host.Refused):
            host.check(sample | {field: level})
    for field, level in [("available_mib", 39000), ("shm_free_mib", 16000), ("encoder_pct", 82)]:
        host.check(sample | {field: level})
        with pytest.raises(host.Refused):
            host.check(sample | {field: level}, admit=True)
    for field, level in [("load1", 11), ("cpu_pct", 40), ("sessions", 1), ("gpu_c", 67), ("gpu_pct", 15)]:
        with pytest.raises(host.Refused):
            host.check(sample | {field: level}, idle=True)


def test_memory_counts_shared_pages_only_in_proportion(tmp_path, monkeypatch):
    from tools.launcher import capacity_host as host

    # Two tasks each map the same 6 MiB plus 1 MiB private.
    for pid in ("50", "51"):
        folder = tmp_path / pid
        folder.mkdir()
        (folder / "io").write_text("read_bytes: 120\nwrite_bytes: 0\n")
        (folder / "smaps_rollup").write_text(
            "1000-2000 [rollup]\nRss: 7168 kB\nPss: 4096 kB\nPrivate_Clean: 512 kB\nPrivate_Dirty: 512 kB\n"
        )
    monkeypatch.setattr(host, "Path", lambda base, pid: tmp_path / pid)
    usage = host.mapped({50, 51, 52})
    assert usage["pss_mib"] == 8 and usage["shared_pss_mib"] == 6 and usage["private_mib"] == 2
    assert usage["unreadable"] == 1


@pytest.mark.parametrize(
    "argv", [["--hardware"], ["--players", "0"], ["--players", "5"], ["--wait", "901"], ["--lock", "file"]]
)
def test_invocations_are_bounded_and_default_offline(argv):
    from tools.launcher import vm_capacity

    with pytest.raises(SystemExit):
        vm_capacity.arguments(argv)
    assert not vm_capacity.arguments([]).hardware
    result = vm_capacity.dry_run(PROFILES["range60"], 1)
    assert result["source"] == "simulation" and result["capacity"] is None


async def test_safety_trip_stops_task_and_waits_for_cleanup():
    import asyncio
    from unittest.mock import Mock

    from tools.launcher import capacity_host as host
    from tools.launcher import vm_capacity

    closed = asyncio.Event()

    async def hung():
        try:
            await asyncio.Future()
        finally:
            await asyncio.sleep(0)
            closed.set()

    monitor = Mock()
    monitor.sample.side_effect = host.Refused("memory headroom")
    with pytest.raises(host.Refused, match="memory"):
        await vm_capacity.guarded(asyncio.create_task(hung()), monitor)
    assert closed.is_set()


async def test_capacity_flags_never_apply_to_personal_or_demo_services(monkeypatch):
    import os
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from tools.launcher import standby

    process = AsyncMock(return_value=SimpleNamespace(wait=AsyncMock(return_value=1)))
    monkeypatch.setattr(standby.asyncio, "create_subprocess_exec", process)
    for unit in (standby.Standby(), standby.Standby("virtax-range-demo-x", owner_pid=os.getpid())):
        unit.state = Mock(return_value={"phase": "off"})
        with pytest.raises(ValueError, match="disposable"):
            await unit.enable(capacity=True)
    process.assert_not_awaited()
    unit = standby.Standby("virtax-range-test-x", owner_pid=os.getpid())
    unit.state = Mock(return_value={"phase": "off"})
    with pytest.raises(ValueError, match="prepare"):
        await unit.enable(capacity=True)
    args = process.await_args.args
    assert "--property=RuntimeMaxSec=180" in args and "--property=MemoryHigh=6G" in args
    assert "--property=MemoryMax=8G" in args and "--property=CPUQuota=600%" in args


def test_curve_rejects_duplicates_simulation_and_noncontiguous_passes():
    from tools.launcher.capacity import curve
    from tools.launcher.vm_capacity import dry_run

    p = PROFILES["range60"]

    def fixture(n, token):
        return dry_run(p, n) | {"source": "hardware", "trial": token, "build": {"driver": "test"}}

    first, second = fixture(1, "a"), fixture(1, "b")
    with pytest.raises(ValueError):
        curve(p, [dry_run(p, 1)])
    with pytest.raises(ValueError):
        curve(p, [first, first])
    with pytest.raises(ValueError):
        curve(PROFILES["range120"], [first, second])
    with pytest.raises(ValueError, match="combination"):
        curve(p, [first, second | {"build": {"driver": "other"}}])
    with pytest.raises(ValueError, match="evidence"):
        curve(p, [first, second | {"passed": False}])
    assert curve(p, [first])["highest_repeatable"] is None
    assert curve(p, [first, second, fixture(3, "z"), fixture(3, "y")])["highest_repeatable"] == 1
    runs = [first, second, fixture(2, "x"), fixture(2, "w")]
    assert curve(p, runs)["highest_repeatable"] == 2
    failure = fixture(2, "v")
    failure["players"][0]["failures"] = ["reconnect"]
    failure["passed"] = False
    result = curve(p, [*runs, failure])
    assert result["highest_repeatable"] == 1
    assert result["curve"][1]["failures"] == ["reconnect"]


def test_missing_invalid_and_throttling_gpu_telemetry_fail_closed():
    from tools.launcher import capacity_host as host

    sample = """<nvidia_smi_log><driver_version>example</driver_version><gpu>
        <product_name>NVIDIA GB10</product_name>
        <utilization><gpu_util>3 %</gpu_util><encoder_util>0 %</encoder_util>
        <decoder_util>0 %</decoder_util></utilization>
        <temperature><gpu_temp>41 C</gpu_temp></temperature>
        <processes><process_info><pid>42</pid></process_info></processes>
        <clocks_event_reasons><sw_thermal_slowdown>Active</sw_thermal_slowdown></clocks_event_reasons>
        </gpu></nvidia_smi_log>"""
    values, processes = host.parse_gpu(sample)
    assert values["gpu_pct"] == 3 and values["gpu_c"] == 41 and values["throttled"]
    assert processes == {42} and values["driver"] == "example" and values["watts"] is None
    for wrong in ("N/A", "NaN"):
        with pytest.raises(host.Refused):
            host.parse_gpu(sample.replace("41 C", wrong))
    with pytest.raises(host.Refused):
        host.parse_gpu(sample.replace("GB10", "other"))


@pytest.mark.parametrize("name", PROFILES)
def test_match_actual_encoder_profile_and_refuse_a_rate_change(monkeypatch, tmp_path, name):
    from tools import venus
    from tools.launcher import capacity_host as host
    from tools.launcher import flight_vm, range_video

    p = PROFILES[name]
    if p.game == "slipstream":
        args = ["-video_size", "1280x720", "-framerate", str(p.fps)]
        active, _ = flight_vm.encoding("av1", p.fps, p.mbps)
    else:
        args = venus.raw_args(p.fps)
        active, _ = range_video.encoding("av1", p.fps, p.mbps)
    monkeypatch.setattr(host, "processes", lambda *_: {42})
    monkeypatch.setattr(host, "Path", lambda *args: tmp_path / "cmdline")
    (tmp_path / "cmdline").write_bytes(b"\0".join(s.encode() for s in [*args, *active]))
    assert host.video_process(tmp_path, p) == {42}
    active[active.index("-b:v") + 1] = "1M"
    (tmp_path / "cmdline").write_bytes(b"\0".join(s.encode() for s in [*args, *active]))
    with pytest.raises(host.Refused, match="setting"):
        host.video_process(tmp_path, p)


async def test_cleanup_attempts_every_unit_even_if_one_disappears(monkeypatch):
    from tools.launcher import capacity_host as host
    from tools.launcher import vm_capacity

    visited = []

    async def close(vm):
        visited.append(vm)
        if vm == 2:
            raise host.Refused("test failure")

    monkeypatch.setattr(vm_capacity, "cleanup_one", close)
    with pytest.raises(host.Refused):
        await vm_capacity.cleanup([1, 2, 3])
    assert sorted(visited) == [1, 2, 3]
