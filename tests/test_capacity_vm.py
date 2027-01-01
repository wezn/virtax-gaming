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
    "argv", [["--hardware"], ["--players", "0"], ["--players", "9"], ["--wait", "901"], ["--lock", "file"]]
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


def measured_fixture(n, token, profile=PROFILES["range60"]):
    from tools.launcher.vm_capacity import dry_run

    result = dry_run(profile, n)
    for player in result["players"]:
        player.update(
            motion=80 if profile.game == "slipstream" else 1000,
            buttons=0 if profile.game == "slipstream" else 40,
            errors=0,
        )
    result.update(
        source="hardware",
        trial=token,
        build={"driver": "test"},
        playing={
            "phase": "playing",
            "seats": [
                dict(encoder_processes=1, charged_mib=900, pss_mib=100, unreadable=0) for _ in range(n)
            ],
        },
        cost={
            "seats": [dict(cores=1.25) for _ in range(n)],
            "viewer": {"cores": 2 * n},
            "relay": {"cores": 0.2},
            "available_mib": {"min": 63000},
            **{
                k: {"max": i + 1}
                for i, k in enumerate(("cpu_pct", "gpu_pct", "encoder_pct", "decoder_pct", "gpu_c"))
            },
        },
    )
    return result


def test_curve_rejects_duplicates_simulation_and_noncontiguous_passes():
    from tools.launcher.capacity import curve
    from tools.launcher.vm_capacity import dry_run

    p = PROFILES["range60"]
    fixture = measured_fixture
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
        args = ["-video_size", "1920x1080", "-framerate", str(p.fps)]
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


@pytest.mark.parametrize(
    "options",
    [
        ["--compute-only"],
        ["--pause-expiry"],
        ["--hardware", "--compute-only", "--profile", "range120"],
        ["--hardware", "--compute-only", "--players", "2"],
        ["--hardware", "--compute-only", "--worker-pss"],
        ["--hardware", "--compute-only", "--pause-expiry"],
        ["--hardware", "--pause-expiry", "--players", "2"],
    ],
)
def test_compute_and_extended_pause_are_separate_bounded_hardware_modes(options):
    from tools.launcher import vm_capacity

    with pytest.raises(SystemExit):
        vm_capacity.arguments([*options, "--lock", "existing", "--out", "new"])


def test_check_prepared_sources_before_boot_and_reject_a_fresh_fallback(monkeypatch):
    from unittest.mock import Mock

    from tools.launcher import capacity_host, flight_cache, vm_capacity, vm_check

    image = Mock(private_boot=True, path=flight_cache.ROOT)
    monkeypatch.setattr(vm_capacity, "assets", lambda marker, helper: helper)
    monkeypatch.setattr(vm_check, "windows", lambda: image)
    monkeypatch.setattr(flight_cache, "current", lambda: None)
    image.valid.return_value = False
    for profile in PROFILES.values():
        with pytest.raises(capacity_host.Refused, match="prepare"):
            vm_capacity.prepared(profile)
    image.valid.return_value = True
    image.private_boot = False
    with pytest.raises(capacity_host.Refused, match="copy-on-write"):
        vm_capacity.prepared(PROFILES["range60"])
    image.private_boot = True
    monkeypatch.setattr(flight_cache, "current", lambda: object())
    for profile in PROFILES.values():
        assert vm_capacity.prepared(profile) == (
            "mesa_vm.py" if profile.game == "slipstream" else "venus_vm.py"
        )
        session = {"machine": {"start": "fresh boot"}, "preparationMs": 1234}
        with pytest.raises(capacity_host.Refused, match="fell back"):
            vm_capacity.preparation(profile, session)
        session["machine"]["start"] = (
            "Clean graphics checkpoint"
            if profile.game == "slipstream"
            else "Copy-on-write disk · 2 shader hits"
        )
        assert vm_capacity.preparation(profile, session) == 1234


async def test_compute_diagnostic_has_no_viewer_or_player_credit(tmp_path, monkeypatch):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from unittest.mock import Mock

    from tools import stage
    from tools.launcher import capacity_host as host
    from tools.launcher import vm_capacity, vm_contention_test
    from tools.launcher.capacity import curve

    binary = tmp_path / ".build/measurements/gpu_load"
    binary.parent.mkdir(parents=True)
    monkeypatch.setattr(stage, "ROOT", tmp_path)
    monitor = SimpleNamespace(scope=tmp_path, samples=[])
    with pytest.raises(host.Refused, match="gpu_load"):
        await vm_capacity.compute(monitor)
    binary.touch(mode=0o700)
    stopped = []

    @asynccontextmanager
    async def compete(path, iterations, batch):
        assert (path, iterations, batch) == (binary, 2500, 4)
        try:
            yield {"kernels": 42}
        finally:
            stopped.append(True)

    async def sample(seconds):
        assert seconds == 6
        monitor.samples.append({"gpu_pct": 100})

    monkeypatch.setattr(vm_contention_test, "compete", compete)
    monkeypatch.setattr(vm_capacity.asyncio, "sleep", sample)
    monkeypatch.setattr(
        host, "group_usage", Mock(side_effect=[{"cpu_s": 1}, {"cpu_s": 2, "peak_mib": 234}])
    )
    monkeypatch.setattr(host, "device_summary", lambda samples: samples[0])
    result = await vm_capacity.compute(monitor)
    assert stopped and result["players"] == [] and result["capacity"] is None
    assert result["cost"]["gpu_pct"] == 100 and result["scope_cpu_s"] == 1
    with pytest.raises(ValueError):
        curve(PROFILES["range60"], [result])


@pytest.mark.parametrize(("phase", "changed"), [("paused", False), ("paused", True), ("off", False)])
async def test_pause_expiry_stays_guarded_through_the_final_sample_and_teardown(
    tmp_path, monkeypatch, phase, changed
):
    import os
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from tools.launcher import capacity_host as host
    from tools.launcher import vm_capacity as harness
    from tools.launcher import vm_service

    monitor = SimpleNamespace(samples=[{"driver": "test"}], units=set(), sample=Mock())
    monkeypatch.setattr(host, "Monitor", lambda *a, **kw: monitor)
    monkeypatch.setattr(harness, "prepared", Mock(side_effect=["cache", "new" if changed else "cache"]))
    monkeypatch.setattr(harness, "measure", AsyncMock(return_value={"chromium": "test"}))
    monkeypatch.setattr(harness, "cleanup", AsyncMock())
    monkeypatch.setattr(harness, "resting", AsyncMock(return_value={"seats": [{"encoder_processes": 0}]}))
    delays = []

    async def delay(seconds):
        delays.append(seconds)

    monkeypatch.setattr(harness.asyncio, "sleep", delay)
    vm = SimpleNamespace(
        unit="virtax-range-test-unit", owner_pid=os.getpid(), state=lambda: {"phase": phase}
    )
    retired = []

    @asynccontextmanager
    async def library(games):
        try:
            yield None, None, {"range": vm}, None
        finally:
            retired.append(True)

    monkeypatch.setattr(harness.vm_demo, "isolated", library)
    args = harness.arguments(["--hardware", "--pause-expiry", "--lock", "existing", "--out", "new"])
    if changed:
        with pytest.raises(host.Refused, match="assets changed"):
            await harness.trial(args, tmp_path)
    elif phase == "paused":
        result = await harness.trial(args, tmp_path)
        assert result["build"]["assets"] == "cache"
        assert result["paused_late"]["seats"][0]["encoder_processes"] == 0
    else:
        with pytest.raises(host.Refused, match="left pause"):
            await harness.trial(args, tmp_path)
    assert delays[-1] > vm_service.RESUME_SECONDS
    assert retired == [True]
    harness.cleanup.assert_awaited_once_with([vm])


@pytest.mark.parametrize("profile", PROFILES.values())
def test_response_splits_end_at_the_same_packet_and_reject_queued_pictures(profile):
    data = simulate(profile)
    result = score(profile, 0, data)
    assert result["response_decode_draw_p95_ms"] == 3
    # Only this fixture has a constant decode delay.
    assert result["input_to_packet_p95_ms"] == pytest.approx(result["input_p95_ms"] - 3)
    picture = next(row for row in data["frames"] if row[2])
    picture[4] = picture[0] - data["edges"][0][0] + 1
    failure = score(profile, 0, data)
    assert failure["failures"] == ["input response"]
    assert failure["responses"] == EDGES - 1
    assert failure["input_max_ms"] < profile.p95_ms


def test_cache_and_worker_helper_must_both_match(tmp_path, monkeypatch):
    from tools import stage
    from tools.launcher.vm_capacity import assets

    monkeypatch.setattr(stage, "CHECKOUT", tmp_path)
    helper = tmp_path / "worker/gpu/tests/test.py"
    helper.parent.mkdir(parents=True)
    helper.write_text("worker version one")
    start = tmp_path / "ready.json"
    start.write_text("first local cache record")
    first = assets(start, helper.name)
    helper.write_text("worker version two")
    second = assets(start, helper.name)
    start.write_text("second local cache record")
    assert len({first, second, assets(start, helper.name)}) == 3


def test_stalled_time_uses_each_groups_own_clock_without_adding_overlapping_waits(tmp_path, monkeypatch):
    from tools.launcher import capacity_host as host

    assert host.stalls(tmp_path) == {}
    (tmp_path / "cpu.pressure").write_text("some avg10=0.15 total=50000\nfull avg10=0.01 total=10000\n")
    (tmp_path / "io.pressure").write_text("some avg10=0.00 total=1000\n")
    initial = host.stalls(tmp_path)
    assert initial == {"cpu_stall_ms": 50, "io_stall_ms": 1}
    (tmp_path / "cpu.pressure").write_text("some avg10=0.05 total=250000\n")
    (tmp_path / "io.pressure").unlink()
    after = host.stalls(tmp_path)
    monkeypatch.setattr(host, "device_summary", lambda samples: {})

    def snapshot(values, seconds):
        row = dict(values, time=seconds, cpu_s=seconds, vmm_cpu_s=seconds / 4)
        return dict(
            scope=row,
            viewer={"cpu_s": seconds},
            relay={"cpu_s": 0},
            seats=[row, dict(row, time=seconds * 2)],
        )

    result = host.interval(snapshot(initial, 0), snapshot(after, 2), [])
    assert result["seats"][0]["cpu_stall_pct"] == 10
    assert result["seats"][1]["cpu_stall_pct"] == 5
    assert result["seats"][1]["cores"] == 0.5
    assert result["seats"][1]["seconds"] == 4
    assert result["seats"][1]["vmm_cpu_s"] == 0.5
    assert "io_stall_pct" not in result["scope"]
    assert "cpu_stall_ms" not in result["viewer"]
    with pytest.raises(host.Refused, match="interval"):
        host.interval(snapshot(after, 2), snapshot(initial, 0), [])


def test_cgroup_file_charge_already_includes_temporary_files(tmp_path):
    from tools.launcher import capacity_host as host

    (tmp_path / "memory.events").write_text("high 0\nmax 0\noom 0\noom_kill 0\n")
    (tmp_path / "memory.current").write_text(str(12 << 20))
    (tmp_path / "memory.peak").write_text(str(13 << 20))
    (tmp_path / "memory.stat").write_text(f"file {7 << 20}\nshmem {5 << 20}\nanon {4 << 20}\n")
    (tmp_path / "cpu.stat").write_text("usage_usec 1000000\n")
    sample = host.group_usage(tmp_path)
    assert sample["charged_mib"] == 12 and sample["peak_mib"] == 13
    assert sample["tmpfs_mib"] == 5 and sample["other_file_mib"] == 2 and sample["anon_mib"] == 4


@pytest.mark.parametrize("counter", ["memory.current", "memory.peak"])
def test_short_memory_spikes_refuse_even_if_the_pressure_events_are_clear(tmp_path, counter):
    from tools.launcher import capacity_host as host

    (tmp_path / "memory.events").write_text("high 0\nmax 0\noom 0\noom_kill 0\n")
    (tmp_path / "memory.current").write_text(str(400 << 20))
    (tmp_path / "memory.peak").write_text(str(5 << 30))
    (tmp_path / "memory.stat").write_text("file 0\nshmem 0\nanon 0\n")
    (tmp_path / "cpu.stat").write_text("usage_usec 0\n")
    assert host.group_usage(tmp_path)["peak_mib"] == 5120
    (tmp_path / counter).write_text(str((5 << 30) + 1))
    with pytest.raises(host.Refused, match="unit memory headroom"):
        host.group_usage(tmp_path)


def test_only_owned_exits_between_reads_have_a_signal(tmp_path):
    import subprocess
    import sys

    from tools.launcher import capacity_host as host

    group = tmp_path / "cgroup.procs"
    with subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE) as child:
        group.write_text(str(child.pid))
        with host.watch_exits({child.pid}, [tmp_path]) as exited:
            assert exited() == set()
            group.write_text("")
            with host.watch_exits({child.pid}, [tmp_path]) as foreign:
                child.communicate(b"exit\n", timeout=5)
                assert exited() == {child.pid}
                assert foreign() == set()
        with host.watch_exits({child.pid}, [tmp_path]) as later:
            assert later() == set()


@pytest.mark.parametrize("case", ["exited", "new", "live", "listed", "other", "hot"])
def test_gpu_sampling_race_needs_positive_exit_and_second_safe_read(tmp_path, monkeypatch, case):
    from unittest.mock import Mock

    from tools.launcher import capacity_host as host

    monitor = host.Monitor(tmp_path, set())
    monitor.baseline = {1}
    monitor.owned_contexts = {2, 3}
    seen = {1, 2, 3, 4} if case == "new" else {1, 2, 3}
    monkeypatch.setattr(host, "host_sample", lambda: ({"gpu_c": 45}, seen))
    monkeypatch.setattr(host, "members", lambda group: {3})
    monkeypatch.setattr(host, "group_usage", lambda group: {})
    current = {"listed": {1, 2, 3}, "other": {1, 3, 4}}.get(case, {1, 3})
    read = Mock(return_value=({"gpu_c": 80 if case == "hot" else 46}, current))
    monkeypatch.setattr(host, "gpu_sample", read)

    def check(usage, **kwargs):
        if usage["gpu_c"] >= 75:
            raise host.Refused("thermal headroom")

    monkeypatch.setattr(host, "check", check)
    exited = Mock(return_value=set() if case == "live" else {2})
    if case == "exited":
        result = monitor._read(False, False, exited)
        assert result["verified_exits"] == result["trial_context_pids"] == 1
        assert monitor.owned_contexts == {3}
        assert monitor.baseline == {1}
    else:
        with pytest.raises(host.Refused, match="thermal" if case == "hot" else "foreign"):
            monitor._read(False, False, exited)
        assert not monitor.samples
    assert read.call_count == int(case not in ("live", "new"))


@pytest.mark.parametrize("owned", [True, False])
def test_encoder_started_during_exit_wait_needs_trial_membership(tmp_path, monkeypatch, owned):
    from tools.launcher import capacity_host as host

    monitor = host.Monitor(tmp_path, set())
    monitor.baseline = {1}
    monitor.owned_contexts = {2, 3}
    group = {3}
    monkeypatch.setattr(host, "host_sample", lambda: ({"gpu_c": 45}, {1, 2, 3}))
    monkeypatch.setattr(host, "members", lambda _: set(group))
    monkeypatch.setattr(host, "group_usage", lambda _: {})
    monkeypatch.setattr(host, "gpu_sample", lambda: ({"gpu_c": 46}, {1, 3, 9}))
    monkeypatch.setattr(host, "check", lambda *args, **kwargs: None)

    def exited(expected):
        if owned:
            group.add(9)
        return {2}

    if owned:
        monitor._read(False, False, exited)
        # It was absent from the first reading, so the next sample adopts it.
        assert 9 not in monitor.baseline and monitor.owned_contexts == {3}
    else:
        with pytest.raises(host.Refused, match="foreign"):
            monitor._read(False, False, exited)
        assert not monitor.samples


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("distinct_fps", 55),
        ("draws", 123),
        ("repeats", 1),
        ("input_p95_ms", None),
        ("input_p95_ms", 50.01),
        ("changes", 1),
        ("responses", 79),
        ("motion", 20),
        ("buttons", 0),
        ("reconnects", 1),
        ("unexpected", 1),
        ("errors", 1),
    ],
)
def test_saved_passes_cannot_contradict_the_required_workload(key, value):
    from tools.launcher.capacity import curve

    report = measured_fixture(1, "a")
    report["players"][0][key] = value
    # Even an internally consistent summary cannot excuse a bad pass.
    report["minimum_fps"] = report["players"][0]["distinct_fps"]
    report["worst_p95_ms"] = report["players"][0]["input_p95_ms"]
    with pytest.raises(ValueError, match="evidence"):
        curve(PROFILES["range60"], [report])


def test_curve_needs_independent_services_and_observed_encoders():
    from tools.launcher.capacity import curve

    report = measured_fixture(2, "a")
    report["playing"]["seats"][0]["encoder_processes"] = 0
    for run in (
        report,
        measured_fixture(2, "b") | {"playing": {}},
        measured_fixture(2, "c") | {"cost": {}},
    ):
        with pytest.raises(ValueError, match="independent"):
            curve(PROFILES["range60"], [run])


@pytest.mark.parametrize("profile", PROFILES.values())
def test_curve_separates_server_and_viewer_and_measures_fairness_within_each_trial(profile):
    from tools.launcher.capacity import curve

    a, b = [measured_fixture(2, t, profile) for t in ("a", "b")]
    for run, delays in [(a, [21, 27]), (b, [32, 33])]:
        for player, delay in zip(run["players"], delays, strict=True):
            player["input_p95_ms"] = delay
        run["worst_p95_ms"] = max(delays)
    a["cost"]["seats"][0]["cores"] = 0.25
    b["players"][0]["draws"] -= 2
    b["players"][0]["distinct_fps"] -= 0.1
    b["minimum_fps"] = b["players"][0]["distinct_fps"]
    a["cost"]["gpu_c"]["max"] = 61
    stopped = {k: a[k] for k in ("source", "profile", "requested")} | dict(
        trial="stopped", stopped="host load"
    )
    result = curve(profile, [a, stopped, b])
    row = result["curve"][0]
    cost = row["cost"]
    assert row["passed"] == 2 and row["stopped"] == 1 and row["worst_p95_ms"] == 33
    assert result["highest_repeatable"] is None
    assert cost["max_fps_spread"] == 0.1 and cost["max_p95_spread_ms"] == 6
    assert cost["mean_service_cores"] == 2 and cost["mean_viewer_cores"] == 4
    assert cost["mean_relay_cores"] == 0.2 and cost["mean_charge_mib"] == 1800
    assert cost["mean_service_pss_mib"] == 200 and cost["peak_gpu_c"] == 61
    b["playing"]["seats"][0]["unreadable"] = 1
    a["cost"]["viewer"]["cores"] = None
    a["cost"]["seats"][1]["cores"] = None
    a["players"][0].update(failures=["input response"], input_p95_ms=None)
    a.update(passed=False, worst_p95_ms=None)
    cost = curve(profile, [a, b])["curve"][0]["cost"]
    assert cost["mean_service_pss_mib"] is None and cost["mean_viewer_cores"] is None
    assert cost["max_p95_spread_ms"] is None and cost["mean_service_cores"] is None
    assert curve(profile, [stopped])["curve"][0]["cost"] is None


def test_curve_reports_incomplete_files_without_echoing_the_input(tmp_path, monkeypatch, capsys):
    import json
    import sys

    from tools.launcher import vm_capacity as harness

    path = tmp_path / "private.json"
    monkeypatch.setattr(harness.os, "umask", lambda mask: 0o077)
    monkeypatch.setattr(sys, "argv", ["vm_capacity", "--curve", str(path)])
    for value in ["", "{", "[]", json.dumps(harness.dry_run(PROFILES["range60"], 1))]:
        path.write_text(value)
        assert harness.main() == 2
        err = capsys.readouterr().err
        assert err and "private" not in err and "Traceback" not in err


def prior_costs(limit):
    reports = []
    for count in range(1, limit + 1):
        for index in range(2):
            run = measured_fixture(count, f"{count}-{index}")
            run["build"].update(
                cpu_count=20, launcher="fixture", worker_pin="pin", chromium="browser", assets="game"
            )
            cost = run["cost"]
            run["playing"]["scope"] = {"peak_mib": 320 * count}
            for seat in run["playing"]["seats"]:
                seat["peak_mib"] = 1800
            cost["viewer"] = {"cores": 0.95 * count}
            cost["scope"] = {"cores": 1.2 * count}
            cost["shm_free_mib"] = {"min": 46000}
            for key in ("cpu_pct", "gpu_pct", "encoder_pct", "decoder_pct"):
                cost[key]["mean"] = 10 * count
            reports.append(run)
    return reports


def test_next_step_projects_one_extra_share_and_never_credits_players():
    from dataclasses import asdict

    from tools.launcher.capacity_step import project

    reports = prior_costs(4)
    reports[-1]["cost"]["cpu_pct"]["mean"] = 58
    reports[-2]["cost"]["gpu_pct"]["mean"] = 61
    expected, plan = project(PROFILES["range60"], 5, reports)
    assert expected == reports[0]["build"]
    # Host plus one share of all services and scope, without adding viewer/relay again.
    assert plan == {
        "source": "projection",
        "capacity": None,
        "profile": asdict(PROFILES["range60"]),
        "previous": 4,
        "prior_minimum": {"available_mib": 63000, "shm_free_mib": 46000},
        "prior_service_peak_mib": 1800,
        "requested": 5,
        "estimated": {
            "cpu_pct": 70.25,
            "trial_cpu_pct": 61.25,
            "scope_cores": 6.0,
            "scope_peak_mib": 1600.0,
            "gpu_pct": 76.25,
            "encoder_pct": 50,
            "decoder_pct": 50,
        },
        "blocked": [],
    }
    with pytest.raises(ValueError):
        project(PROFILES["range60"], 6, reports)
    with pytest.raises(ValueError):
        project(PROFILES["range60"], 5, reports[1:])
    with pytest.raises(ValueError):
        project(PROFILES["range60"], 5, [*reports, reports[-1]])


@pytest.mark.parametrize(
    "key,field,value",
    [
        ("cpu_pct", "mean", 64),
        ("gpu_pct", "mean", 64),
        ("encoder_pct", "mean", 64),
        ("decoder_pct", "mean", 64),
        ("scope", "cores", 7.2),
        ("available_mib", "min", 40959),
        ("shm_free_mib", "min", 20479),
    ],
)
def test_next_step_screens_worst_cost_across_repeats(key, field, value):
    from tools.launcher.capacity_step import project

    reports = prior_costs(4)
    reports[-2]["cost"][key][field] = value
    _, plan = project(PROFILES["range60"], 5, reports)
    assert ("scope_cores" if key == "scope" else key) in plan["blocked"]


def test_next_step_retains_a_failure_or_rejects_missing_counters():
    from tools.launcher.capacity_step import project

    runs = prior_costs(2)
    runs.pop()
    runs[-1]["players"][1]["failures"] = ["input p95"]
    runs[-1]["passed"] = False
    with pytest.raises(ValueError):
        project(PROFILES["range60"], 2, runs)
    runs[-1].update(stopped="hardware in use")
    _, plan = project(PROFILES["range60"], 2, runs)
    assert plan["previous"] == 1
    for invalid in (None, -1, float("inf"), float("nan"), "2", True):
        runs[0]["cost"]["scope"]["cores"] = invalid
        with pytest.raises(ValueError):
            project(PROFILES["range60"], 2, runs)


def test_larger_trials_require_evidence_and_allow_an_offline_screen(tmp_path, capsys, monkeypatch):
    import json
    import sys

    from tools.launcher import vm_capacity as runner

    base = ["--hardware", "--lock", "lock", "--out", "unused"]
    for count in range(5, 9):
        with pytest.raises(SystemExit):
            runner.arguments([*base, "--players", str(count)])
        simulated = runner.dry_run(PROFILES["range60"], count)
        assert simulated["passed"] and simulated["capacity"] is None
    capsys.readouterr()
    files = []
    for i, run in enumerate(prior_costs(4)):
        path = tmp_path / f"trial{i}.json"
        path.write_text(json.dumps(run))
        files.append(str(path))
    options = ["--players", "5", "--previous", *files]
    assert runner.arguments([*base, *options]).hardware
    monkeypatch.setattr(runner.host, "exclusive", lambda *_: pytest.fail("Offline screen tried to launch"))
    monkeypatch.setattr(sys, "argv", ["vm_capacity", *options])
    assert runner.main() == 0
    assert json.loads(capsys.readouterr().out)["source"] == "projection"
    (tmp_path / "trial0.json").write_text("private")
    assert runner.main() == 2
    assert "private" not in capsys.readouterr().err


async def test_refused_projection_does_not_take_the_hardware_lock(tmp_path, monkeypatch):
    import json

    from tools.launcher import vm_capacity as runner

    runs = prior_costs(1)
    runs[0]["cost"]["encoder_pct"]["mean"] = 45
    files = []
    for i, run in enumerate(runs):
        path = tmp_path / f"run-{i}"
        path.write_text(json.dumps(run))
        files.append(str(path))
    args = runner.arguments(
        ["--hardware", "--lock", "lock", "--out", "unused", "--players", "2", "--previous", *files]
    )
    monkeypatch.setattr(runner.asyncio.get_running_loop(), "add_signal_handler", lambda *_: None)
    monkeypatch.setattr(runner.host, "exclusive", lambda *_: pytest.fail("Unsafe projection took the lock"))
    result = await runner.hardware(args, tmp_path)
    assert result["stopped"] == "insufficient projected headroom"
    assert result["projection"]["blocked"] == ["encoder_pct"]
    assert result["capacity"] is None


def test_next_step_respects_a_costly_first_pass_at_the_requested_count():
    from tools.launcher.capacity_step import project

    runs = prior_costs(2)[:-1]
    runs[-1]["cost"]["encoder_pct"]["mean"] = 81
    _, plan = project(PROFILES["range60"], 2, runs)
    assert plan["blocked"] == ["encoder_pct"]
    assert plan["estimated"]["encoder_pct"] == 81
    runs[-1]["cost"]["encoder_pct"]["mean"] = 30
    runs[0]["playing"]["scope"]["peak_mib"] = 2560
    _, plan = project(PROFILES["range60"], 2, runs)
    assert plan["blocked"] == ["scope_peak_mib"]


@pytest.mark.parametrize(
    "change", ["worker_pin", "driver", "launcher", "assets", "cpu_count", "current_load"]
)
async def test_changed_previous_build_or_load_is_rejected_before_any_vm(change, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from tools.launcher import capacity_host as host
    from tools.launcher import vm_capacity as runner

    settings = runner.arguments(["--hardware", "--players", "2", "--lock", "existing", "--out", "new"])
    monitor = SimpleNamespace(samples=[{"driver": "test", "cpu_pct": 15}], sample=Mock())
    monkeypatch.setattr(host, "Monitor", lambda *_, **kw: monitor)
    monkeypatch.setattr(runner.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(runner, "prepared", lambda profile: "game")
    monkeypatch.setattr(runner.vm_demo, "isolated", lambda *_: pytest.fail("Unexpected launch"))
    measured = runner.comparison("browser", "test") | {"assets": "game"}
    message = "insufficient CPU headroom"
    if change != "current_load":
        measured[change] = "changed"
        message = "different build or host"
    with pytest.raises(host.Refused, match=message):
        await runner.trial(
            settings, tmp_path, expected=measured, projection={"estimated": {"trial_cpu_pct": 60}}
        )
    assert monitor.sample.call_count == 3


async def test_allowed_step_runs_exactly_one_guarded_trial_and_keeps_its_failure(tmp_path, monkeypatch):
    import json
    from contextlib import contextmanager

    from tools.launcher import vm_capacity as runner

    trials = prior_costs(4)
    files = []
    for i, run in enumerate(trials):
        path = tmp_path / f"previous-{i}"
        path.write_text(json.dumps(run))
        files.append(str(path))
    args = runner.arguments(
        ["--hardware", "--lock", "existing", "--out", "new", "--players", "5", "--previous", *files]
    )
    stages = []

    @contextmanager
    def lock(path, wait):
        assert path == args.lock
        stages.append("locked")
        try:
            yield
        finally:
            stages.append("released")

    async def run(settings, scope, *, expected, projection):
        assert stages == ["locked"]
        assert settings.players == 5 and expected == trials[0]["build"]
        assert not projection["blocked"] and projection["source"] == "projection"
        stages.append("tested")
        return {"source": "hardware", "passed": False}

    monkeypatch.setattr(runner.asyncio.get_running_loop(), "add_signal_handler", lambda *_: None)
    monkeypatch.setattr(runner.host, "exclusive", lock)
    monkeypatch.setattr(runner, "trial", run)
    result = await runner.hardware(args, tmp_path)
    assert stages == ["locked", "tested", "released"]
    assert not result["passed"] and result["source"] == "hardware"
    assert result["projection"]["capacity"] is None


def test_service_peak_is_a_per_unit_guard_even_when_the_scope_is_small():
    from tools.launcher.capacity_step import project

    runs = prior_costs(4)
    # No extrapolation or summing nonconcurrent high water marks.
    runs[-2]["playing"]["seats"][2]["peak_mib"] = 4500
    _, plan = project(PROFILES["range60"], 5, runs)
    assert not plan["blocked"] and plan["prior_service_peak_mib"] == 4500
    runs[-2]["playing"]["seats"][2]["peak_mib"] = 5120
    _, plan = project(PROFILES["range60"], 5, runs)
    assert plan["blocked"] == ["service_peak_mib"]
    runs[-2]["playing"]["seats"][2]["peak_mib"] = None
    with pytest.raises(ValueError):
        project(PROFILES["range60"], 5, runs)


@pytest.mark.parametrize("phase", ["preloaded", "paused", "paused_late"])
def test_check_every_recorded_memory_peak_before_increasing_load(phase):
    from tools.launcher.capacity_step import project

    runs = prior_costs(2)
    runs[-1][phase] = dict(scope={"peak_mib": 3500}, seats=[{"peak_mib": 1300}, {"peak_mib": 5121}])
    _, plan = project(PROFILES["range60"], 3, runs)
    assert set(plan["blocked"]) == {"service_peak_mib", "scope_peak_mib"}
    assert plan["prior_service_peak_mib"] == 5121
    assert plan["estimated"]["scope_peak_mib"] == 5250
    runs[-1][phase]["seats"].pop()
    with pytest.raises(ValueError):
        project(PROFILES["range60"], 3, runs)


def test_curve_attributes_extremes_to_their_own_player_service_and_trial():
    from tools.launcher.capacity import curve

    profile = PROFILES["range60"]
    a, b = [measured_fixture(2, t) for t in ("a", "b")]
    a["players"][0].update(distinct_fps=59.9, draws=1198)
    a["minimum_fps"] = 59.9
    b["players"][1].update(input_p95_ms=46, input_to_packet_p95_ms=37, response_decode_draw_p95_ms=11)
    b["worst_p95_ms"] = 46
    b["cost"]["seats"][1].update(cpu_stall_pct=1.2, io_stall_pct=0.01, throttle_ms=0)
    b["players"].reverse()
    stopped = {k: a[k] for k in ("source", "profile", "requested")} | dict(
        trial="stopped", stopped="host load"
    )
    row = curve(profile, [a, stopped, b])["curve"][0]
    low, slow = row["player_evidence"]
    assert (low["trial"], low["seat"], low["lowest_fps"], low["highest_p95"]) == (1, 0, True, False)
    assert (slow["trial"], slow["seat"], slow["lowest_fps"], slow["highest_p95"]) == (2, 1, False, True)
    assert low["service_cpu_stall_pct"] is None
    assert slow["service_cpu_stall_pct"] == 1.2
    assert slow["service_io_stall_pct"] == 0.01 and slow["service_throttle_ms"] == 0
    assert slow["input_p95_ms"] == 46
    assert slow["input_to_packet_p95_ms"] == 37 and slow["response_decode_draw_p95_ms"] == 11
    assert curve(profile, [stopped])["curve"][0]["player_evidence"] == []


def test_curve_keeps_ties_and_failed_peer_without_substituting_another_latency():
    from tools.launcher.capacity import curve

    profile = PROFILES["range60"]
    run = measured_fixture(3, "tied")
    for player in run["players"]:
        player["input_p95_ms"] = 45
    run["worst_p95_ms"] = 45
    tied = curve(profile, [run])["curve"][0]["player_evidence"]
    assert len(tied) == 3 and all(p["lowest_fps"] and p["highest_p95"] for p in tied)
    run["players"][0].update(distinct_fps=59.9, draws=1198)
    run["players"][2].update(failures=["input response"], responses=0, input_p95_ms=None)
    run.update(passed=False, minimum_fps=59.9, worst_p95_ms=None)
    row = curve(profile, [run])["curve"][0]
    low, lost = row["player_evidence"]
    assert row["worst_p95_ms"] is None
    assert not low["highest_p95"] and not lost["highest_p95"]
    assert lost["seat"] == 2 and lost["responses"] == 0 and lost["input_p95_ms"] is None
    assert lost["failures"] == ["input response"]


@pytest.mark.parametrize("index", [True, 1.0])
def test_numeric_alias_cannot_select_a_service(index):
    from tools.launcher.capacity import curve

    run = measured_fixture(2, "alias")
    run["players"][1]["seat"] = index
    with pytest.raises(ValueError, match="independent seat"):
        curve(PROFILES["range60"], [run])


def test_unreaped_owned_task_requires_pidfd_exit_and_exact_cgroup(monkeypatch, tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    from tools.launcher import capacity_host as host

    group = Path("/proc/self/cgroup").read_text().strip()
    if not group.startswith("0::/"):
        pytest.skip("The trial monitor requires cgroup v2")
    unit = host.CGROUP / group.removeprefix("0::/")
    # Simulate a read that missed the task. Do not move any process.
    monkeypatch.setattr(host, "members", lambda group: set())
    with subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE) as child:
        with host.watch_exits({child.pid}, [unit]) as observed:
            assert not observed()
            child.stdin.write(b"done\n")
            child.stdin.flush()
            os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
            assert observed() == {child.pid}
            # Also cover a task already missing when the next sample begins.
            with host.watch_exits({child.pid}, [unit]) as late:
                assert late() == {child.pid}
            with host.watch_exits({child.pid}, [tmp_path]) as foreign:
                assert not foreign()
            with host.watch_exits(set(), [unit]) as new:
                assert not new()
            child.wait(timeout=5)
            assert not observed()


@pytest.mark.parametrize("case", ["exits", "stays", "foreign", "new"])
def test_exit_wait_needs_a_pinned_owned_task_that_really_ends(monkeypatch, tmp_path, case):
    import subprocess
    import sys
    import time
    from pathlib import Path
    from threading import Timer

    from tools.launcher import capacity_host as host

    group = Path("/proc/self/cgroup").read_text().strip()
    if not group.startswith("0::/"):
        pytest.skip("The trial monitor requires cgroup v2")
    unit = host.CGROUP / group.removeprefix("0::/")
    # The kernel omits an exiting task here before its descriptor reports it.
    monkeypatch.setattr(host, "members", lambda group: set())
    monkeypatch.setattr(host, "EXIT_GRACE", 0.2 if case == "stays" else 5)
    with subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE) as child:
        previous = set() if case == "new" else {child.pid}
        groups = [tmp_path if case == "foreign" else unit]
        with host.watch_exits(previous, groups) as exited:
            assert not exited()
            started = time.monotonic()
            # Reap immediately, as a service supervisor would.
            timer = Timer(0.1, lambda: child.communicate(b"done\n", timeout=5))
            if case == "exits":
                timer.start()
            result = exited({child.pid})
            elapsed = time.monotonic() - started
            timer.cancel()
            if case == "exits":
                timer.join()
                assert result == {child.pid} and elapsed < 4
            else:
                assert not result and child.poll() is None
                # Nothing foreign or new gets any extra time.
                assert elapsed < (2 if case == "stays" else 0.1)
        if child.poll() is None:
            child.communicate(b"done\n", timeout=5)


@pytest.mark.parametrize("case", ["reaped", "other pid", "other group", "nested", "denied", "missing"])
def test_uncertain_exit_cannot_prove_trial_membership(tmp_path, monkeypatch, case):
    from pathlib import Path

    from tools.launcher import capacity_host as host

    monkeypatch.setattr(host, "CGROUP", tmp_path)
    unit = tmp_path / "trial.service"
    unit.mkdir()

    def read(path):
        if case == "denied":
            raise PermissionError
        if path == Path("/proc/22/cgroup"):
            return {
                "other group": "0::/another.service\n",
                "nested": "0::/trial.service/worker\n",
            }.get(case, "0::/trial.service\n")
        assert path == Path("/proc/self/fdinfo/11")
        return {"reaped": "Pid:\t-1\n", "other pid": "Pid:\t23\n", "missing": ""}.get(case, "Pid:\t22\n")

    monkeypatch.setattr(Path, "read_text", read)
    assert not host.unreaped_member(22, 11, [unit])


def test_curve_keeps_preloads_pauses_and_active_costs_separate():
    from tools.launcher.capacity import curve

    a, b = [measured_fixture(2, tag) for tag in ("one", "two")]
    for sample, run in enumerate((a, b)):
        for phase, charged in [("preloaded", 300), ("playing", 400), ("paused", 500)]:
            seats = [
                dict(
                    charged_mib=charged + 10 * sample,
                    anon_mib=100,
                    tmpfs_mib=120,
                    other_file_mib=30,
                    peak_mib=800 + sample,
                    pss_mib=70,
                    private_mib=50,
                    shared_pss_mib=20,
                    unreadable=0,
                    encoder_processes=int(phase != "paused" or i == 0),
                )
                for i in range(2)
            ]
            costs = [
                dict(
                    cores=2,
                    seconds=2 + i,
                    encoder_cpu_s=1,
                    vmm_cpu_s=0.5,
                    reads_mib=6,
                    writes_mib=3,
                    cpu_stall_pct=i + sample,
                    io_stall_pct=0.1,
                    throttle_ms=3,
                )
                for i in range(2)
            ]
            view = dict(pss_mib=60, private_mib=32, shared_pss_mib=28, unreadable=0)
            stage = run[phase] = dict(phase=phase, seats=seats, viewer=view, relay=dict(view, pss_mib=20))
            cost = dict(
                run["cost"], seats=costs, scope={"cores": 4.8}, seconds=3, zone_c={"max": 65 + sample}
            )
            if phase == "playing":
                run["cost"] = cost
            else:
                stage["cost"] = cost
    # Only the first trial observed the extended pause.
    a["paused_late"] = dict(
        a["paused"], phase="paused", seats=[dict(s, encoder_processes=0) for s in a["paused"]["seats"]]
    )
    report = curve(PROFILES["range60"], [a, b])
    assert report["highest_repeatable"] is None
    row = report["curve"][0]
    assert row["passed"] == row["completed"] == 2
    phases = row["phases"]
    assert phases["preloaded"]["services"]["charged_mib"] == 610
    assert phases["paused"]["services"]["encoder_processes"] == 1
    assert phases["paused_late"]["observations"] == 1
    assert phases["paused_late"]["services"]["encoder_processes"] == 0
    play = phases["playing"]
    assert play["observations"] == 2
    assert play["services"]["charged_mib"] == 810 and play["services"]["tmpfs_mib"] == 240
    assert play["services"]["anon_mib"] == 200 and play["services"]["other_file_mib"] == 60
    assert play["services"]["pss_mib"] == 140 and play["services"]["shared_pss_mib"] == 40
    assert play["services"]["private_mib"] == 100 and play["viewer"]["pss_mib"] == 60
    assert play["relay"]["pss_mib"] == 20 and play["viewer"]["cores"] == 4
    assert play["services"]["cores"] == 4 and play["relay"]["cores"] == 0.2
    assert play["services"]["encoder_cores"] == 0.833
    assert play["services"]["vmm_cores"] == 0.417
    assert play["services"]["reads_mib"] == 12 and play["services"]["writes_mib"] == 6
    assert play["max_service_cpu_stall_pct"] == 2 and play["max_service_io_stall_pct"] == 0.1
    assert play["peak_zone_c"] == 66
    assert play["max_service_peak_mib"] == 801
    # A missing process hides only its own group's process counters.
    b["playing"]["seats"][0]["unreadable"] = 1
    b["cost"]["seats"][1]["vmm_cpu_s"] = None
    del b["cost"]["seats"][1]["cpu_stall_pct"]
    a["paused"]["viewer"]["unreadable"] = 1
    b["preloaded"]["cost"]["seats"][0]["reads_mib"] = None
    phases = curve(PROFILES["range60"], [a, b])["curve"][0]["phases"]
    play = phases["playing"]
    for key in ["pss_mib", "private_mib", "shared_pss_mib", "reads_mib", "writes_mib", "vmm_cores"]:
        assert play["services"][key] is None
    assert play["services"]["charged_mib"] == 810 and play["viewer"]["pss_mib"] == 60
    assert play["max_service_cpu_stall_pct"] is None
    assert phases["paused"]["viewer"]["pss_mib"] is None
    assert phases["preloaded"]["services"]["reads_mib"] is None
    assert phases["preloaded"]["services"]["pss_mib"] == 140


def test_partial_process_counters_do_not_turn_into_storage_traffic(monkeypatch):
    from tools.launcher import capacity_host as host

    monkeypatch.setattr(host, "device_summary", lambda samples: {})

    def sample(t, missing):
        group = dict(time=t, cpu_s=t, reads_mib=20 * t, writes_mib=t, unreadable=missing)
        return dict(seats=[group], relay=group, viewer=group, scope={"time": t, "cpu_s": t})

    for start, end in [(1, 0), (0, 1), (1, 1), (0, 0)]:
        result = host.interval(sample(0, start), sample(2, end), [])
        for entry in [result["viewer"], result["relay"], *result["seats"]]:
            assert entry["reads_mib"] == (None if start or end else 40)
            assert entry["writes_mib"] == (None if start or end else 2)
            assert entry["cores"] == 1


def test_resting_snapshots_without_rates_and_stopped_runs_keep_no_false_zeros():
    from tools.launcher.capacity import curve

    profile = PROFILES["range60"]
    run = measured_fixture(1, "one")
    run["paused"] = {"phase": "paused", "seats": [dict(run["playing"]["seats"][0])]}
    stopped = dict(source="hardware", trial="stopped", requested=2, profile=run["profile"], stopped="busy")
    active, unknown = curve(profile, [run, stopped])["curve"]
    assert unknown["phases"] == {}
    pause = active["phases"]["paused"]
    assert pause["observations"] == 1
    assert pause["services"]["charged_mib"] == 900
    assert pause["services"]["cores"] is pause["services"]["reads_mib"] is pause["peak_gpu_pct"] is None
    assert pause["viewer"]["pss_mib"] is None
    run["paused"]["cost"] = {"seats": []}
    with pytest.raises(ValueError, match="phase"):
        curve(profile, [run])
    run["paused"] = run["playing"]
    with pytest.raises(ValueError, match="phase"):
        curve(profile, [run])


@pytest.mark.parametrize("game", ["range", "slipstream"])
@pytest.mark.parametrize("mode", ["capacity", "personal", "demo", "missing flag", "shared"])
async def test_service_requires_prepared_assets_only_during_capacity(game, mode, tmp_path, monkeypatch):
    import asyncio
    from contextlib import nullcontext
    from unittest.mock import Mock

    from tools.launcher import vm_service

    suffix = {"personal": "", "demo": "-demo-123"}.get(mode, "-test-a012345678")
    directory = tmp_path / f"virtax-{game}{suffix}"
    monkeypatch.setenv("RUNTIME_DIRECTORY", str(directory))
    monkeypatch.delenv("VIRTAX_PLAYER_ID", raising=False)
    monkeypatch.setenv("VIRTAX_CAPACITY_TRIAL", "" if mode == "missing flag" else "1")
    monkeypatch.setenv("VIRTAX_GAME_TEMPORARY_OWNER", "123")
    monkeypatch.setenv("VIRTAX_SHARED_SHADERS", "use" if mode == "shared" else "off")
    monkeypatch.setattr(
        vm_service.sys, "argv", ["service", game, "once", "ticket", "av1", "60", "balanced"]
    )
    monkeypatch.setattr(vm_service.os, "umask", Mock())
    monkeypatch.setattr(vm_service, "follow_process", lambda *_: nullcontext())
    monkeypatch.setattr(asyncio.get_running_loop(), "add_signal_handler", Mock())

    async def check(room):
        assert room.machine.prepared_only == (mode == "capacity")
        if game == "range":
            assert room.machine.markers == (mode == "capacity")

    monkeypatch.setattr(vm_service.VMService, "run", check)
    if mode == "shared":
        with pytest.raises(ValueError, match="ordinary prepared"):
            await vm_service.main()
    else:
        await vm_service.main()
