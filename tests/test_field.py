"""The field harness must fail closed without needing a GPU, browser or SSH server."""

import asyncio
import fcntl
import json
import shutil
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import ClientSession, WSMsgType

from clients.native import trial
from tools import gamecast, slipstream
from tools.field import __main__ as cli
from tools.field import host, stages, timing, transport, viewer


def job(*extra):
    return next(cli.jobs(cli.arguments(["--dry-run", "--out", "ignored", *extra])))


def trace():
    # True host offset +100 ms. 2 ms uplink and 4 ms downlink.
    view = {
        "sync": [(0, 102, 103, 7), (150, 252, 253, 157)],
        "start": 20,
        "end": 120,
        "frames": [
            dict(generation=1, id=1, serial=254, received=9, draw=10, down=False),
            dict(generation=1, id=2, serial=255, received=48, draw=52, down=True, ack=7),
            dict(generation=1, id=3, serial=255, received=55, draw=56, down=True),
            dict(generation=2, id=1, serial=0, received=60, draw=61, down=True),
            dict(generation=2, id=8, received=63),
        ],
        "edges": [dict(generation=1, id=2, at=30, down=True)],
        "hits": [dict(at=180, draw=210, sound=200), dict(at=310, draw=323, sound=None)],
        "private": "do not export",
    }
    sender = {
        "frames": [
            dict(generation=f["generation"], id=f["id"], sent=f["received"] + 96, bytes=1000)
            for f in view["frames"]
        ],
        "edges": [dict(at=132, down=True, sequence=7)],
    }
    return view, sender


def test_calibration_accounts_for_asymmetry_clock_error_and_drift():
    clock = timing.Clock(trace()[0]["sync"], ppm=0, precision_ms=0)
    assert clock.offset(40) == (99, 3)
    up, error = clock.link(30, 132, upstream=True)
    down, _ = clock.link(48, 144, upstream=False)
    assert abs(up - 2) <= error and abs(down - 4) <= error
    assert up + down == 6
    assert timing.Clock(clock.exchanges).offset(40)[1] > error
    for event in (0, 151, float("nan")):
        with pytest.raises(timing.Invalid):
            clock.offset(event)
    with pytest.raises(timing.Invalid):
        clock.link(30, 91, upstream=True)
    with pytest.raises(timing.Invalid):
        timing.Clock([(1, 1, 1, 2), (100, 170, 171, 105)]).offset(50)


@pytest.mark.parametrize(
    "bad", [[(0, 0, 0, 1)], [(0, 3, 2, 4), (8, 9, 10, 13)], [(0, 3, 3, 9), (8, 9, 9, 10)]]
)
def test_reject_bad_calibration(bad):
    with pytest.raises(timing.Invalid):
        timing.Clock(bad)


def test_pair_at_the_changed_picture_count_repeats_and_keep_trailing_freeze():
    view, sender = trace()
    sender["frames"][1].update(ready=139, encoded=142, parsed=143, ordinal=2)
    report = timing.summarize(view, sender, 60)
    (edge,) = report["events"]
    assert edge["input_to_draw"] == 22
    assert edge["up"] + edge["host"] + edge["down"] + edge["packet_to_draw"] == pytest.approx(22)
    assert (edge["to_encoder"], edge["encode"], edge["send_queue"]) == (7, 3, 1)
    assert report["drawn"] == 3
    assert report["pacing"]["fps"] == 30
    assert report["distinct"]["fps"] == 20
    assert report["pacing"]["max_gap_ms"] == 59
    assert report["pacing"]["freezes"] == 1
    assert report["received_without_draw"] == 1
    assert report["video_mbps"] == 0.32
    assert report["hits"] == 2
    assert report["sound_minus_score_ms"] == dict(n=1, p50=-10, p95=-10, p99=-10)
    assert "do not export" not in json.dumps(report)
    del view["frames"][0]["serial"]
    assert timing.summarize(view, sender, 60)["distinct"] is None


@pytest.mark.parametrize(
    "damage",
    [
        lambda v, s: v["frames"][1].update(ack=6),
        lambda v, s: v["frames"][1].update(down=False),
        lambda v, s: v["frames"][1].update(draw=47),
        lambda v, s: v["frames"][1].update(submit=50, decoded=49),
        lambda v, s: v["frames"][1].update(present=51),
        lambda v, s: v["frames"][1].update(id=1),
        lambda v, s: s["frames"][1].update(ready=131, encoded=143, parsed=143, ordinal=2),
        lambda v, s: s["frames"][1].update(sent=160),
        lambda v, s: s["frames"][1].update(sent=float("nan")),
        lambda v, s: s["frames"].pop(1),
        lambda v, s: s["edges"].clear(),
        lambda v, s: s["edges"][0].update(down=False),
        lambda v, s: v["edges"][0].update(at=49),
    ],
)
def test_do_not_salvage_ambiguous_measurements(damage):
    view, sender = trace()
    damage(view, sender)
    with pytest.raises(timing.Invalid):
        timing.summarize(view, sender, 60)


def test_plan_alternates_viewer_order_and_bounds_each_turn():
    plan = list(cli.jobs(cli.arguments(["--dry-run", "--pairs", "4", "--out", "ignored"])))
    assert [row["viewer"] for row in plan] == ["native", "chromium", "chromium", "native"] * 2
    assert all(row["simulate"] and row["headless"] and row["network"] == "loopback" for row in plan)
    for seconds in (2, 10, 60, 600):
        times = viewer.schedule(seconds)
        assert len(times) % 2 == 0 and len(times) >= 4
        assert sorted(set(times)) == times
        assert min(times) > 0 and max(times) < seconds * 1000 - 400


@pytest.mark.parametrize(
    "args",
    [
        ["--local-vm"],
        ["--remote"],
        ["--remote", "--network", "ethernet", "--device", "0"],
        ["--dry-run", "--network", "internet"],
        ["--dry-run", "--decoder", "cuda"],
        ["--dry-run", "--game", "slipstream", "--hits", "1"],
        ["--dry-run", "--seconds", "601"],
        ["--local-vm", "--lock", "lock", "--wait", "901"],
    ],
)
def test_invalid_request_never_starts_a_session(args):
    with pytest.raises(SystemExit):
        cli.arguments([*args, "--out", "ignored"])


async def test_one_disposable_invited_game_on_ipv4_loopback(monkeypatch):
    monkeypatch.setattr(host.players.PlayerStandby, "enable", AsyncMock(side_effect=AssertionError))
    async with host.tenant("range", True) as (app, vm, nonce):
        assert len(nonce) == 32
        assert app.socket.getsockname() == ("127.0.0.1", app.port)
        assert app.user.games == ("range",)
        assert app.machines == [vm]
        await vm.enable(keep=False)
        assert vm.state()["phase"] == "ready"
        # The run's token is enough without a gateway, and nothing else is.
        async with ClientSession() as http:
            for token, status in ((app.token, 200), ("wrong", 401)):
                headers = {"Authorization": "Bearer " + token}
                async with http.get(app.base + "/api/library", headers=headers) as reply:
                    assert reply.status == status
        assert app.authorize(None)
        folder = vm.directory.parent
    assert not folder.exists()


async def test_real_turn_holds_one_lock_through_cleanup(tmp_path, monkeypatch):
    lock = tmp_path / "existing"
    lock.write_bytes(b"untouched")
    events = []

    def held():
        with lock.open() as check, pytest.raises(BlockingIOError):
            fcntl.flock(check, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def sample(*args, **kwargs):
        held()
        events.append("counters")
        return dict(gpu_pct=0, cpu_pct=1, load1=0)

    @asynccontextmanager
    async def tenant(*args):
        held()
        events.append("open")
        try:
            yield SimpleNamespace(port=40001, token="fake"), SimpleNamespace(enable=AsyncMock()), "nonce"
        finally:
            held()
            events.append("cleanup")

    async def disconnect(_):
        held()
        raise ConnectionError

    monkeypatch.setattr(host, "revision", lambda _: host.PIN)
    monkeypatch.setattr(host, "tenant", tenant)
    monkeypatch.setattr(host.vm_demo, "wait_for", AsyncMock())
    monkeypatch.setattr(trial, "check_others", lambda _: held())
    monkeypatch.setattr(trial, "sample", sample)
    monkeypatch.setattr(host.vm_demo, "check_idle", lambda: (held(), events.append("idle")))
    request = {**job(), "simulate": False}
    with pytest.raises(timing.Invalid):
        await host.serve(request, None, 0, disconnect)
    with pytest.raises(host.Refused):
        with lock.open() as busy:
            fcntl.flock(busy, fcntl.LOCK_EX | fcntl.LOCK_NB)
            await host.serve(request, lock, 0, disconnect)
    assert not events
    with pytest.raises(ConnectionError):
        await host.serve(request, lock, 0, disconnect)
    assert events == ["idle", "counters", "idle", "open", "cleanup", "idle"]
    assert lock.read_bytes() == b"untouched"
    with lock.open() as free:
        fcntl.flock(free, fcntl.LOCK_EX | fcntl.LOCK_NB)


async def test_outer_socket_retains_only_timing_and_numeric_frame_ids():
    trace = {"frames": [], "generations": 0, "edges": [], "changes": 0}

    class Socket:
        async def __aiter__(self):
            for data in ('["key","Secret",true]', '["key","Space",true,7]'):
                yield SimpleNamespace(
                    type=WSMsgType.TEXT, data=data, json=lambda data=data: json.loads(data)
                )

        send_bytes = AsyncMock()

    socket = host.ObservedSocket(Socket(), trace)
    async for _ in socket:
        pass
    for message in (b"\1\1\0\0\0secret", b"\x0b", b"\1\1\0\0\0secret"):
        await socket.send_bytes(message)
    assert [timing.key(f) for f in trace["frames"]] == [(1, 1), (2, 1)]
    assert trace["changes"] == 1 and len(trace["edges"]) == 1 and trace["edges"][0]["sequence"] == 7
    assert "secret" not in json.dumps(trace).lower()


async def test_transport_uses_only_an_explicit_private_master(monkeypatch):
    monkeypatch.setenv("VIRTAX_FIELD_SSH", "-oBadOption")
    monkeypatch.setenv("VIRTAX_FIELD_ROOT", "/path")
    with pytest.raises(transport.Failed):
        transport.remote_command("control")
    monkeypatch.setenv("VIRTAX_FIELD_SSH", "test-host")
    command = transport.remote_command("control")
    assert "StrictHostKeyChecking=yes" in command and "ClearAllForwardings=yes" in command
    launch = AsyncMock(return_value=SimpleNamespace(wait=AsyncMock(return_value=0)))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    await transport.forward("control", "test-host", 40001)
    args = launch.call_args.args
    assert "127.0.0.1:40001:127.0.0.1:40001" in args
    assert "-O" in args and "GatewayPorts=no" in args
    with pytest.raises(timing.Invalid):
        await transport.forward("control", "test-host", "arbitrary")


async def test_failure_is_retained_without_private_data_or_a_retry(tmp_path, monkeypatch):
    path = tmp_path / "report"
    args = cli.arguments(["--dry-run", "--out", str(path)])
    fake = AsyncMock(side_effect=[RuntimeError("private URL"), transport.Failed("refused")])
    monkeypatch.setattr(transport, "session", fake)
    monkeypatch.setattr(cli.device, "build", lambda: {"app": "a" * 40})
    with path.open("x") as output:
        assert await cli.run(args, output) == 1
    text = path.read_text()
    assert "private URL" not in text
    rows = [json.loads(line) for line in text.splitlines()]
    assert rows[0]["sessions"] == 4
    assert rows[2]["status"] == "viewer" and rows[4]["status"] == "refused"


def outcome():
    view, sender = trace()
    view.update(
        renderer="metal",
        decoder="videotoolbox",
        hardware_decode=True,
        format_ok=True,
        output=[1920, 1080],
        decoded_size=[1920, 1080],
        pixel_format="NV12",
        hz=60,
        vsync=False,
        cores=1,
        audio_packets=2,
    )
    sender.update(
        simulation=False,
        boot="boot",
        matched=True,
        app="d" * 40,
        worker="e" * 40,
        target_mbps=18,
        connections=1,
        changes=0,
        generations=1,
    )
    return {**job(), "simulate": False, "hits": 2}, view, sender


@pytest.mark.parametrize(
    ("client", "server"),
    [
        ({"decoded_size": [1280, 720]}, {}),
        ({"pixel_format": None}, {}),
        ({"format_ok": False}, {}),
        ({}, {"changes": 1}),
        ({}, {"connections": 2}),
        ({}, {"generations": 2}),
    ],
)
def test_mismatch_retains_diagnostics_without_scoring(client, server):
    request, view, sender = outcome()
    result = cli.safe_result(request, {**view, **client}, {**sender, **server})
    assert result["status"] == "unmatched"
    assert result["decoded_size"] == client.get("decoded_size", [1920, 1080])
    assert result["reconnects"] == server.get("connections", 1) - 1
    assert "response" not in result


@pytest.mark.parametrize(
    "key", ["decoder", "renderer", "pixel_format", "chrome", "decoded_size", "output", "vsync"]
)
def test_never_export_untrusted_browser_strings(key):
    request, view, sender = outcome()
    with pytest.raises(timing.Invalid):
        cli.safe_result(request, {**view, key: "hidden"}, sender)


def test_sanitized_record_has_only_relative_clock_times(monkeypatch):
    request, view, sender = outcome()
    monkeypatch.setattr(viewer, "schedule", lambda _: [10])
    result = cli.safe_result(request, view, sender)
    assert result["status"] == "ok"
    assert result["events"][0]["at"] == 10
    assert "frames" not in result and "edges" not in result
    assert "private" not in json.dumps(result)
    assert "exchanges" in result["sync"] and "received" not in json.dumps(result["sync"])


@pytest.mark.parametrize("reply", [b"", b"done\n", b"unexpected\n"])
async def test_disconnect_or_premature_done_during_admission_releases_turn(monkeypatch, reply):
    reader = asyncio.StreamReader()
    started = asyncio.Event()
    cleaned = asyncio.Event()

    async def queued(*args):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    monkeypatch.setattr(host, "serve", queued)
    task = asyncio.create_task(host.connected(reader, job(), None, 0))
    await started.wait()
    reader.feed_data(reply)
    reader.feed_eof()
    with pytest.raises(timing.Invalid):
        await task
    assert cleaned.is_set()


async def test_normal_close_waits_for_host_cleanup(monkeypatch):
    reader = asyncio.StreamReader()
    events = []

    async def run(job, lock, wait, exchange):
        await exchange({})
        await asyncio.sleep(0)
        events.append("released")
        return {"ok": True}

    def offer(_):
        events.append("ready")
        reader.feed_data(b"done\n")

    monkeypatch.setattr(host, "serve", run)
    monkeypatch.setattr(host, "emit", offer)
    assert await host.connected(reader, job(), None, 0) == {"ok": True}
    assert events == ["ready", "released"]


def test_native_audio_uses_mixed_onset_including_silence(monkeypatch):
    probe = viewer.Native(None, None, job(), None)
    probe.scores = viewer.Scores()
    hit = probe.scores.hit = {"sound": None}
    monkeypatch.setattr(viewer, "now", lambda: 100)
    packet = SimpleNamespace(opus=False, data=bytes(1920))
    probe.onset = lambda: -1
    probe.audio(packet, 0)
    assert hit["sound"] is None
    probe.onset = lambda: 48 * 20
    probe.audio(packet, 0)
    probe.onset = lambda: 48 * 30
    probe.audio(packet, 5)
    assert hit["sound"] == 120
    assert probe.audio_packets == 3


async def test_binary_change_during_measurement_disqualifies_session(tmp_path, monkeypatch):
    path = tmp_path / "report"
    args = cli.arguments(["--dry-run", "--pairs", "1", "--viewer", "native", "--out", str(path)])
    builds = iter([{"app": "a" * 40, "native": name * 64} for name in "ab"])
    monkeypatch.setattr(cli.device, "build", lambda: next(builds))
    monkeypatch.setattr(cli, "trial", AsyncMock(return_value={"app": "a" * 40, "status": "ok"}))
    with path.open("x") as output:
        assert await cli.run(args, output) == 1
    assert json.loads(path.read_text().splitlines()[-1])["status"] == "unmatched"


async def test_field_client_rejects_headless_chromium_even_with_fullscreen():
    cdp = SimpleNamespace(send=AsyncMock())
    for version in ({}, {"userAgent": "Mozilla/5.0 HeadlessChrome/159.0.0.0"}):
        cdp.send.return_value = version
        with pytest.raises(timing.Invalid):
            await viewer.check_window(cdp)
    cdp.send.return_value = {"userAgent": "Mozilla/5.0 Chrome/159.0.0.0"}
    await viewer.check_window(cdp)
    cdp.send.assert_called_with("Browser.getVersion")


def test_stage_tracing_is_opt_in_and_needs_a_real_vm():
    assert job()["stages"] is False
    traced = cli.arguments(["--local-vm", "--lock", "lock", "--stages", "--out", "ignored"])
    assert all(j["stages"] for j in cli.jobs(traced))
    with pytest.raises(SystemExit):
        job("--stages")


async def test_trace_replaces_only_the_service_of_its_own_unit(monkeypatch):
    calls = []

    async def spawn(*args, **kwargs):
        calls.append(args)

    async def enable(self, **kwargs):
        for command in self.commands:
            await asyncio.create_subprocess_exec(*command)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(host.players.PlayerStandby, "enable", enable)
    vm = host.DiagnosticPlayer.__new__(host.DiagnosticPlayer)
    vm.commands = [("git", host.SERVICE), ("systemd-run", "--user", "-m", host.SERVICE, "range")]
    await vm.enable()
    assert calls[0] == ("git", host.SERVICE)
    assert calls[1] == ("systemd-run", "--user", "-m", host.DIAGNOSTIC, "range")
    assert asyncio.create_subprocess_exec is spawn
    # If the launcher changes, fail instead of reporting an untraced game.
    for commands in ([], [("systemd-run", "-m", "other")]):
        vm.commands = commands
        with pytest.raises(timing.Invalid):
            await vm.enable()


def counters(*lines):
    result = stages.Counters("av1_nvenc")
    for at, line in lines:
        result.line(line, at)
    return result


def test_encoder_boundaries_stay_unknown_unless_index_size_and_order_agree():
    c = counters((1, b"A_0_0_0"), (4, b"B_0_0_90"), (5, b"A_1_1_0"), (9, b"B_1_1_80"), (11, b"A_2_2_0"))
    assert c.stages(0, 5) == (1, 4)
    # A late completion notice leaves only the combined interval.
    assert c.stages(1, 8) == (5, None)
    assert c.stages(2, 20) is None
    assert counters((1, b"A_0_0_0"), (1, b"B_0_0_90")).stages(0, 5) is None
    for bad in (b"A_2_2_0", b"A_1_7_0", b"B_0_0_1", b"garbage", b"A_-1_-1_0"):
        damaged = counters((1, b"A_0_0_0"), (2, b"B_0_0_90"), (3, bad))
        assert damaged.damaged and damaged.stages(0, 5) is None


@pytest.mark.parametrize(
    "encoder,removed,valid",
    [
        ("av1_nvenc", 3, True),
        ("av1_nvenc", 9, False),
        ("av1_nvenc", -1, False),
        ("h264_nvenc", 0, True),
        ("h264_nvenc", 1, False),
    ],
)
def test_one_wrong_packet_size_discards_the_encoder_trace(encoder, removed, valid):
    c = stages.Counters(encoder)
    for at, line in enumerate((b"A_0_0_0", b"B_0_0_900", b"A_1_1_0", b"B_1_1_800")):
        c.line(line, at)
    trace = stages.Trace(None, "range")
    trace.rows = [(1, 1, c, 0, 900, 5, None), (1, 2, c, 1, 800 - removed, 6, None)]
    assert [row[-1] for row in trace.snapshot()] == ([(0, 1), (2, 3)] if valid else [None, None])


def test_attach_rejects_unrelated_encoder_records():
    def rows(**change):
        row = dict(generation=1, seq=1, encoder="av1_nvenc", ordinal=1, length=90, parsed=10)
        row.update(change)
        return [[*row.values(), (7, 2), (4, 8)]]

    frame = {"generation": 1, "id": 1, "bytes": 90, "sent": 11}
    frames = [dict(frame)]
    assert stages.attach(frames, rows()) == {
        "encoder": "av1_nvenc",
        "measured": 1,
        "split": 1,
        "packets": 1,
    }
    assert frames[0] == {
        **frame,
        "parsed": 10,
        "ordinal": 1,
        "serial": 7,
        "captured": 2,
        "ready": 4,
        "encoded": 8,
    }
    for change in (dict(seq=2), dict(encoder="other"), dict(length=89), dict(parsed=12), dict(parsed=1)):
        with pytest.raises(timing.Invalid):
            stages.attach([dict(frame)], rows(**change))
    with pytest.raises(timing.Invalid):
        stages.attach([dict(frame)], rows() * 2)


def test_host_delay_splits_into_stages_that_add_up():
    view, sender = trace()
    sender["frames"][1].update(parsed=143, ordinal=2, captured=135, ready=136, encoded=142)
    (event,) = timing.responses(view, sender, timing.Clock(view["sync"]))
    assert event["host"] == 12
    assert (event["guest_to_scanout"], event["scanout_to_encoder"]) == (3, 1)
    assert (event["to_encoder"], event["encode_to_packet"], event["send_queue"]) == (4, 7, 1)
    assert event["encode"] + event["mux_to_parser"] == event["encode_to_packet"]
    sender["frames"][1]["ready"] = 131
    with pytest.raises(timing.Invalid):
        timing.responses(view, sender, timing.Clock(view["sync"]))


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs FFmpeg")
async def test_real_encoder_counters_match_the_parsed_packets(tmp_path):
    trace = stages.Trace(tmp_path, "range")
    raw = """ffmpeg -nostdin -loglevel error -f rawvideo -pixel_format nv12 -video_size 64x64 -framerate 60
        -probesize 32 -analyzeduration 0 -i pipe:0 -c:v libaom-av1 -usage realtime -cpu-used 8
        -lag-in-frames 0 -threads 1 -f ivf -flush_packets 1 pipe:1""".split()
    sent = []
    submit = trace.submit(AsyncMock())
    async with trace.process(slipstream.process)(*raw) as proc:
        packets = trace.parser(gamecast.ivf_frames)(proc.stdout)
        for i in range(12):
            proc.stdin.write(bytes([40 + 9 * i]) * 6144)
            await proc.stdin.drain()
            packet = await asyncio.wait_for(anext(packets), 10)
            if i:  # The first packet only warms the encoder.
                await submit(None, i, len(packet), 60)
                sent.append(dict(generation=1, id=i, bytes=len(packet), sent=stages.now()))
    result = stages.attach(sent, trace.snapshot())
    assert result["packets"] == 11 and result["measured"] >= 1
    assert [f["ordinal"] for f in sent] == list(range(1, 12))
    assert not list(tmp_path.iterdir())


async def test_wait_for_a_steady_window_before_pressing_a_key(monkeypatch):
    clock = [0.0]

    async def sleep(seconds):
        clock[0] += seconds * 1000

    monkeypatch.setattr(viewer, "now", lambda: clock[0])
    monkeypatch.setattr(viewer.asyncio, "sleep", sleep)
    raised = []
    # Focus arrives, is lost again during the fullscreen animation, then holds.
    await viewer.settled(
        lambda: "focus" if clock[0] < 500 or 900 < clock[0] < 2000 else None,
        lambda: raised.append(clock[0]),
    )
    assert clock[0] >= 3000
    assert len(raised) == 1
    for problem, requests in (("focus", 15), ("screen", 0)):
        raised.clear()
        with pytest.raises(transport.Failed, match=problem):
            await viewer.settled(lambda problem=problem: problem, lambda: raised.append(1))
        assert abs(len(raised) - requests) <= 1


async def test_ask_again_when_the_first_request_for_focus_is_ignored(monkeypatch):
    clock = [0.0]
    raised = []

    async def sleep(seconds):
        clock[0] += seconds * 1000

    monkeypatch.setattr(viewer, "now", lambda: clock[0])
    monkeypatch.setattr(viewer.asyncio, "sleep", sleep)
    await viewer.settled(lambda: None if raised else "focus", lambda: raised.append(1))
    assert len(raised) == 1


@pytest.mark.parametrize(
    ("window", "events", "hidden", "index", "problem"),
    [
        (True, True, 0, 0, None),
        (False, True, 0, 0, "focus"),
        (True, False, 0, 0, "focus"),  # The viewer has not seen the focus event and drops keys.
        (True, True, -1, 0, "screen"),
        (True, True, 0, 1, "screen"),
    ],
)
def test_native_window_needs_focus_on_the_primary_display(window, events, hidden, index, problem):
    def display(_, output):
        output[3] = index
        return hidden

    probe = viewer.Native(None, None, job(), "nonce")
    probe.display = display
    player = SimpleNamespace(lib=SimpleNamespace(vx_focused=lambda _: window), handle=None)
    playback = SimpleNamespace(player=player, controls=SimpleNamespace(focused=events))
    assert probe.window(playback) == problem
