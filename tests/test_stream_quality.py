"""Video flow control and compatible, single-use encoder warmup."""

import asyncio
import socket
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from tools import gamecast, venus
from tools.launcher import avc, flight_vm, session
from tools.launcher.quality import (
    AV1_DEEP,
    AVC_HIGH,
    RATES,
    SMALL,
    STREAMS,
    Recovery,
    options,
    reduce_rate,
    scaled_rate,
    smaller_picture,
)
from tools.launcher.range_video import RangeVideo, encoding


@pytest.mark.parametrize("height,encoder", [(1080, encoding), (1080, flight_vm.encoding)])
async def test_only_a_high_profile_capable_vm_client_can_request_fast_avc(height, encoder):
    request = {"codec": AVC_HIGH, "fps": "120", "quality": "high"}
    assert options(request, height, 60)["codec"] == "av1"
    assert options({**request, "codec": "h264"}, height, 60, virtual=True)["fps"] == 60
    fast = options(request, height, 60, virtual=True)
    assert fast == {"codec": AVC_HIGH, "fps": 120, "quality": "high"}
    window = gamecast.FrameWindow()
    send = AsyncMock()
    await session.capture(
        Mock(),
        fast["fps"],
        window,
        (height * 16 // 9, height),
        codec=fast["codec"],
        quality=fast["quality"],
        h264=send,
        av1=AsyncMock(side_effect=AssertionError),
    )
    send.assert_awaited_once()
    assert (120, "balanced") in window.presets
    args, parser = encoder(AVC_HIGH, 120, send.await_args.kwargs["bitrate"])
    assert parser is avc.access_units and args[args.index("-level:v") + 1] == "5.2"
    assert "h264_nvenc" in args


@pytest.mark.parametrize("encoder", [encoding, flight_vm.encoding])
def test_ten_bit_video_only_for_viewers_that_ask(encoder):
    for codec in ("av1", AV1_DEEP):
        for fps in (30, 60, 90, 120):
            args, parser = encoder(codec, fps, 20)
            assert parser is gamecast.ivf_frames
            assert ("-highbitdepth" in args) is (codec == AV1_DEEP)
            # A new connection starts a new encoder. Nothing else needs a keyframe.
            assert int(args[args.index("-g") + 1]) > 120 * 3600 * 24


def test_frame_budget_has_room_for_a_steady_round_trip():
    now = 0
    pending = gamecast.FrameWindow(lambda: now)
    for seq in range(1, 91):
        now = seq / 60
        pending.offer(seq, 10000, 60)
        # At 200 ms there are 12 outstanding frames, even on a stable link.
        if seq > 12:
            pending.discard(seq - 12)
    pending.discard(-1)
    assert len(pending.frames) == 12
    now += 0.21
    with pytest.raises(gamecast.PlaybackStalled):
        pending.offer(91, 20000, 60)
    assert 91 not in pending.frames


async def test_delivery_estimate_uses_drawn_bytes_and_drains_before_reuse():
    now = 0
    pending = gamecast.FrameWindow(lambda: now)
    for seq in range(1, 7):
        pending.offer(seq, 120000 if seq == 1 else 20000, 60)
    task = asyncio.create_task(pending.goodput())
    for seq in range(1, 7):
        await asyncio.sleep(0)
        assert not task.done()
        now += 0.02
        pending.discard(seq)
        pending.discard(seq)
    assert await task == pytest.approx(8)
    assert not pending.history
    pending.offer(1, 40000, 30)
    pending.discard(1)
    assert await pending.goodput() is None


async def test_allow_a_large_backlog_to_drain_only_while_draws_continue():
    now = 0
    pending = gamecast.FrameWindow(lambda: now)
    pending.DRAIN_SECONDS = 0.05
    for seq in range(1, 5):
        pending.offer(seq, 60_000, 120)
    task = asyncio.create_task(pending.goodput())
    await asyncio.sleep(0)
    pending.discard(1)
    await asyncio.sleep(0.06)
    assert not task.done()
    for seq in (2, 3, 4):
        now += 0.24
        pending.discard(seq)
    assert await task == pytest.approx(2)
    pending.offer(1, 60_000, 30)
    assert await pending.goodput() is None
    assert 1 in pending.frames  # No sequence reuse on a timed-out viewer.


def test_lower_settings_only_come_from_the_ladder():
    assert reduce_rate(1080, 120, "high", 8.4) == (30, "economy")
    assert reduce_rate(1080, 60, "high", 15) == (60, "economy")
    assert reduce_rate(1080, 60, "balanced", None) is None
    for height, rates in RATES.items():
        for fps, modes in rates.items():
            for tier, goal in modes.items():
                for bandwidth in (0.1, 5, 10, 25, 40, 150):
                    lower = reduce_rate(height, fps, tier, bandwidth)
                    if lower is None:
                        assert goal == rates[min(rates)]["economy"]
                    else:
                        hz, name = lower
                        assert hz <= fps
                        assert rates[hz][name] < goal


async def test_bound_initial_burst_until_a_real_draw():
    pending = gamecast.FrameWindow()
    for seq in (1, 2, 3):
        await pending.submit(seq, 100000, 120)
    fourth = asyncio.create_task(pending.submit(4, 2000, 120))
    await asyncio.sleep(0)
    assert not fourth.done() and pending.inflight == 300000
    pending.discard(1)
    await fourth
    assert pending.inflight == 202000
    for seq in (2, 3, 4, 4):
        pending.discard(seq)
    assert not pending.frames and pending.inflight == 0


async def test_stop_bursts_when_a_busy_connection_suddenly_stops_delivering():
    now = 0
    pending = gamecast.FrameWindow(lambda: now)
    for seq in range(1, 11):
        pending.offer(seq, 60_000, 120)
        now += 0.009
        if seq >= 5:
            pending.discard(seq - 4)
    await pending.submit(11, 60_000, 120)
    now += 0.025
    blocked = asyncio.create_task(pending.submit(12, 60_000, 120))
    await asyncio.sleep(0)
    assert not blocked.done()
    pending.discard(7)
    await blocked
    assert 12 in pending.frames


async def test_a_late_receipt_does_not_reopen_the_whole_send_window():
    now = 0
    pending = gamecast.FrameWindow(lambda: now)
    for seq in range(1, 11):
        pending.offer(seq, 60_000, 120)
        now += 0.009
        if seq >= 5:
            pending.discard(seq - 4)
    # Several delayed receipts arrive separately. Sending more frames on
    # the first one would fill the new link with old encoder references.
    now += 0.06
    blocked = asyncio.create_task(pending.submit(11, 60_000, 120))
    for seq in (7, 8, 9):
        await asyncio.sleep(0)
        assert not blocked.done()
        pending.discard(seq)
    await blocked
    assert list(pending.frames) == [10, 11]


async def test_a_new_stable_round_trip_can_replace_the_previous_floor():
    now = 0
    pending = gamecast.FrameWindow(lambda: now)
    for seq in range(35):
        pending.offer(seq, 50_000, 120)
        now += 0.025 if seq == 0 else 0.14
        pending.discard(seq)
        if seq < 5:
            assert pending.best == pytest.approx(0.025)
    assert pending.best == pytest.approx(0.14)
    for seq in range(35, 51):
        await pending.submit(seq, 50_000, 120)
        now += 1 / 120
    for seq in range(35, 51):
        pending.discard(seq)
    await pending.goodput()
    assert pending.best == 1 and not pending.round_trips


async def test_after_first_receipt_refill_a_long_but_healthy_link():
    now = 0
    pending = gamecast.FrameWindow(lambda: now)
    for seq in range(1, 4):
        await pending.submit(seq, 65_000, 120)
        now += 1 / 120
    now = 0.155
    for seq in range(1, 4):
        pending.discard(seq)
    # No further receipt is due until 155 ms after frame four. Stopping
    # at a fixed number of bytes here would cap a 120 fps stream at 20 fps.
    async with asyncio.timeout(0.08):
        for seq in range(4, 22):
            await pending.submit(seq, 65_000, 120)
            now += 1 / 120
    assert len(pending.frames) == 18


@pytest.mark.parametrize("manual", [True, False])
async def test_vm_switch_reserves_new_delta_ids_and_ignores_late_draws(manual):
    now = 0
    window = gamecast.FrameWindow(lambda: now)
    window.recovery = Recovery(1080, 120, "high")
    window.switch_ready = lambda *args: True
    for seq in range(1, 11):
        window.offer(seq, 10_000, 120)
        if seq <= 8:
            now += 0.08
            window.discard(seq)
    if manual:
        window.selection = 60, "high"
    else:
        window.recovery.choice = window.recovery.target
    # Switching should take no network round trip on this healthy path.
    async with asyncio.timeout(0.1):
        assert await window.goodput() is None
    assert not window.frames and not window.inflight and not window.history
    window.selection = window.recovery.choice = None

    async def frames():
        for _ in range(8):
            yield bytes(60_000)

    ws = Mock(send_bytes=AsyncMock())
    # The new keyframe plus seven deltas fit in the known 80 ms path.
    async with asyncio.timeout(0.1):
        await gamecast.send_frames(ws, 120, window, frames())
    sent = [int.from_bytes(call.args[0][1:5], "little") for call in ws.send_bytes.await_args_list]
    assert sent == [1, *range(11, 18)]
    window.discard(9)
    window.discard(10)
    assert list(window.frames) == sent and window.inflight == 480_000
    assert not window.drained.is_set()
    for seq in sent:
        window.discard(seq)
    assert window.drained.is_set() and not window.inflight


@pytest.mark.parametrize("reason", ["unconfirmed", "congestion", "stalled", "desktop", "no-change"])
async def test_mode_switch_still_drains_when_a_fresh_window_would_be_unsafe(reason):
    now = 0
    window = gamecast.FrameWindow(lambda: now)
    window.recovery = Recovery(1080, 120, "high")
    window.switch_ready = lambda *args: True
    for seq in range(1, 10):
        window.offer(seq, 20_000, 120)
        now += 0.005
        if seq != 1 or reason != "unconfirmed":
            window.discard(seq)
    window.offer(10, 20_000, 120)
    if reason == "congestion":
        window.recovery.lowering = True
        window.recovery.choice = 60, "economy", 360
    elif reason != "no-change":
        window.selection = 60, "balanced"
    if reason == "stalled":
        now += 0.1
    if reason == "desktop":
        window.switch_ready = None
    drain = asyncio.create_task(window.goodput())
    await asyncio.sleep(0)
    assert not drain.done()
    for seq in list(window.frames):
        window.discard(seq)
    await drain
    assert not window.frames and not window.round_trips


async def test_tuning_interrupts_a_blocked_frame_without_an_old_reference():
    now = 0
    pending = gamecast.FrameWindow(lambda: now)
    pending.presets = {(30, "economy")}
    for seq in range(1, 4):
        await pending.submit(seq, 65_000, 120)
    blocked = asyncio.create_task(pending.submit(4, 65_000, 120))
    await asyncio.sleep(0)
    assert not blocked.done()
    pending.request(30, "economy")
    with pytest.raises(gamecast.PlaybackStalled):
        await blocked
    assert 4 not in pending.frames


async def test_recent_delivery_rate_excludes_the_fast_link_before_a_drop():
    now = 0
    pending = gamecast.FrameWindow(lambda: now)
    for seq in range(1, 49):
        pending.offer(seq, 50_000, 120)
        now += 0.01 if seq <= 43 else 0.15
        pending.discard(seq)
    # Each frame left after the last receipt. Its 10 ms on an empty route is not delivery time.
    assert await pending.goodput() == pytest.approx(0.4 / (0.15 - 0.01))


async def test_a_late_last_frame_is_not_mistaken_for_a_slow_link():
    now = 0
    pending = gamecast.FrameWindow(lambda: now)

    def draw(seq, at):
        nonlocal now
        now = at
        pending.discard(seq)

    # A 15 Mbps link and a 140 ms route, always with several frames queued.
    for seq in range(1, 41):
        now = seq * 0.0107 - 0.0107
        pending.offer(seq, 20_000, 120)
        while min(pending.frames) * 0.0107 + 0.14 <= now:
            draw(first := min(pending.frames), first * 0.0107 + 0.14)
            now = seq * 0.0107
    # The full window then stops the sender before its last frame.
    left = now = 0.5
    pending.offer(41, 20_000, 120)
    for seq in list(pending.frames)[:-1]:
        draw(seq, max(now, seq * 0.0107 + 0.14))
    draw(41, max(left + 0.14, now) + 0.0107)
    assert pending.history[-1][0] - pending.history[-2][0] > 0.06
    assert await pending.goodput() > 12


@pytest.mark.parametrize("codec", ["av1", "h264"])
async def test_manual_tuning_requires_a_valid_mode_and_drains_old_references(codec):
    now = 0
    pending = gamecast.FrameWindow(lambda: now)
    ws = Mock(closed=False, send_bytes=AsyncMock())
    launched = []
    remember = Mock()

    async def source(sock, fps, window, size, **settings):
        launched.append((fps, settings))
        if len(launched) == 1:
            window.offer(1, 1400, fps)
            window.request(120, "ultra")
            if codec == "h264":
                assert not window.selection
            window.request(42, "high")
            window.request(30, "-bad")
            window.request(30, "high")
            window.offer(2, 1400, fps)
            pytest.fail("sent an old reference")
        assert not window.frames and window.selection is None
        ws.send_bytes.assert_awaited_once_with(b"\x0b\x1ehigh")

    task = asyncio.create_task(
        session.capture(
            ws,
            60,
            pending,
            (1920, 1080),
            codec=codec,
            quality="balanced",
            av1=source,
            h264=source,
            on_tune=remember,
        )
    )
    await asyncio.sleep(0)
    assert not task.done()
    ws.send_bytes.assert_not_awaited()
    pending.discard(1)
    await task
    remember.assert_called_once_with(30, "high")
    assert launched == [(60, {"bitrate": 18}), (30, {"bitrate": 20})]


def test_scaled_outputs_only_reduce_video_and_preserve_widescreen():
    assert smaller_picture(1080, 5) == 720
    assert smaller_picture(1080, 3) == 540
    assert smaller_picture(720, 1.7) == 360
    assert smaller_picture(360, 5) is None
    for height, rate in SMALL.items():
        for codec in ("av1", "h264"):
            for encode in (encoding, flight_vm.encoding):
                if height >= 1080:
                    continue
                args, _ = encode(codec, 30, rate, height=height)
                assert args[args.index("-s:v") + 1] == f"{height * 16 // 9}x{height}"
                assert args[args.index("-b:v") + 1] == f"{rate}M"
            cpu = avc.encoder_args(30, (3840, 2160), rate, software=True, height=height)
            assert cpu.count("-s:v") == cpu.count("-filter_threads") == 1


async def test_shrink_only_below_lowest_mode_and_stop_at_bound():
    pending = gamecast.FrameWindow()
    pending.goodput = AsyncMock(side_effect=[4.8, 2.7, 1.65, 0.5])
    ws = Mock(closed=False, send_bytes=AsyncMock(), close=AsyncMock())
    video = AsyncMock(side_effect=gamecast.PlaybackStalled)
    await session.capture(ws, 60, pending, (1920, 1080), codec="av1", quality="balanced", av1=video)
    assert [c.kwargs for c in video.await_args_list] == [
        {"bitrate": 18},
        {"height": 720, "bitrate": 3},
        {"height": 540, "bitrate": 2},
        {"height": 360, "bitrate": 1},
    ]
    assert all(c.args[3] == (1920, 1080) for c in video.await_args_list)
    assert ws.send_bytes.await_count == 3
    ws.close.assert_awaited_once_with(code=1013, message=b"Playback stalled")


@pytest.mark.parametrize(
    ("height", "requested", "delivered", "expected", "scaled"),
    [
        (1080, 120, 15.0, 120, 900),
        (1080, 120, 12.0, 120, 720),
        (1080, 90, 13.0, 90, 900),
        (1080, 90, 10.0, 90, 720),
        (1080, 120, 9.5, 60, 900),
        (1080, 90, 4.8, 60, 720),
        (1080, 60, 2.7, 60, 540),
        (1080, 30, 2.7, 30, 540),
        (720, 60, 1.9, 60, 360),
    ],
)
async def test_game_adaptation_keeps_motion_without_resizing_monitor(
    height, requested, delivered, expected, scaled
):
    window = gamecast.FrameWindow()
    window.goodput = AsyncMock(return_value=delivered)
    ws = Mock(closed=False, send_bytes=AsyncMock())
    video = AsyncMock(side_effect=[gamecast.PlaybackStalled, None])
    monitor = height * 16 // 9, height
    await session.capture(
        ws, requested, window, monitor, codec="av1", quality="high", av1=video, prefer_motion=True
    )
    picture = video.await_args
    assert picture.args == (ws, expected, window, monitor)
    rate = STREAMS[scaled][expected]["economy"] if expected > 60 else SMALL[scaled]
    assert picture.kwargs == {"height": scaled, "bitrate": rate}
    ws.send_bytes.assert_awaited_once_with(b"\x0a" + scaled.to_bytes(2, "little") + bytes([rate, expected]))


def test_soft_congestion_requires_sustained_slow_motion_and_queue_growth():
    probe = Recovery(1080, 120, "high")
    slow = [(i / 100, 27_000) for i in range(48)]
    normal = [(i / 120, 27_000) for i in range(48)]
    trips = [0.080 + (i % 12) * 0.004 for i in range(24)]
    probe.observe(48, slow, [0.14] * 24)
    probe.observe(48, normal, trips)
    # Delay jumps halfway through a healthy stream.
    probe.observe(48, [*normal[:24], *((t + 0.1, n) for t, n in normal[24:])], trips)
    assert not probe.choice
    probe.observe(48, slow, trips)
    assert not probe.choice
    probe.observe(64, slow, trips)
    assert not probe.choice
    probe.observe(72, slow, trips)
    assert probe.lowering and probe.choice == (120, "economy", None)
    probe.change(*probe.choice, 1, up=False)
    assert not probe.lowering and not probe.choice
    probe.change(60, "economy", 360, 2, up=False)
    probe.observe(56, [(i / 50, 2000) for i in range(48)], trips)
    assert not probe.choice


def test_a_clear_drop_lowers_quality_before_the_queue_stalls():
    fast = [(i / 120, 30_000) for i in range(40)]
    end = fast[-1][0]
    waited = [0.04] * 16 + [0.05, 0.06, 0.07, 0.08, 0.09, 0.09, 0.09, 0.09]

    def result(tail, trips, held=0):
        probe = Recovery(1080, 120, "balanced")
        probe.falling([*fast, *((end + t, size) for t, size in tail)], trips, [0] * 40 + [held] * 8)
        return probe.choice

    trickle = [(0.02 * i, 30_000) for i in range(1, 9)]
    assert result(trickle, waited) == (120, "economy", 720)
    # The length of the route makes no difference. The sender's own pauses do.
    assert result(trickle, [t + 0.02 for t in waited]) == (120, "economy", 720)
    assert not result(trickle, [t + 0.1 for t in waited], held=0.012)
    # One long delay as the route changes does not hide the new speed.
    assert result([(0.15 + t, size) for t, size in trickle], waited) == (120, "economy", 720)
    # A deeper drop delays each frame for longer, so fewer have to arrive.
    deep = [(i / 120, 30_000) for i in range(1, 5)] + [(0.033 + 0.027 * i, 30_000) for i in range(1, 5)]
    assert result(deep, waited)[2] and not result([*deep[:-1], (0.117, 30_000)], waited)
    assert not result(deep, waited, held=0.012)
    # Three very slow frames are enough, but not a hold next to two short waits.
    quick = [(i / 120, 30_000) for i in range(1, 6)]
    assert result([*quick, *((0.042 + 0.041 * i, 30_000) for i in range(1, 4))], waited)[2]
    assert not result([*quick, (0.14, 30_000), (0.16, 30_000), (0.175, 30_000)], waited)
    # Too few slow frames, a game drawing slowly by itself and a Wi-Fi hold.
    assert not result(trickle[:6], waited)
    assert not result(trickle, [0.04] * 24)
    assert not result([(0.2 + 0.002 * i, 30_000) for i in range(8)], waited)


def test_network_path_change_that_temporarily_slows_draws_never_lowers_quality():
    probe = Recovery(1080, 120, "high")
    slow = [(i / 90, 31_000) for i in range(48)]
    for n in (8, 16, 24):
        probe.observe(48 + n, slow, [0.04] * (24 - n) + [0.14] * n)
    probe.observe(80, slow, [0.14] * 24)
    probe.observe(120, slow, [0.14] * 8 + [0.16] * 16)
    assert not probe.choice


@pytest.mark.parametrize("floors", [(86, 121, 148, 155), (89, 97, 136, 148)])
def test_a_longer_route_with_a_busy_renderer_is_not_a_growing_queue(floors):
    # The two directions of a 76 -> 136 ms path change arrive separately.
    # While the renderer was busy the game itself produced only 85 fps.
    probe = Recovery(1080, 120, "high")
    frames = [(i / 85, 31_000) for i in range(48)]
    for seq, floor in enumerate(floors, 2):
        probe.observe(seq * 24, frames, [floor / 1000] * 24)
    assert not probe.choice


def test_a_latency_step_cannot_confirm_pressure_from_the_previous_route():
    probe = Recovery(1080, 120, "high")
    frames = [(i / 85, 31_000) for i in range(48)]
    probe.observe(48, frames, [0.09] * 24)
    probe.observe(64, frames, [0.09] * 8 + [0.12] * 16)
    probe.observe(72, frames, [0.15] * 24)
    probe.observe(88, frames, [0.15] * 8 + [0.166] * 16)
    assert not probe.choice
    # Sustained pressure on the new route still has to lower the bitrate.
    probe.observe(112, frames, [0.15] * 8 + [0.166] * 16)
    assert probe.lowering


def test_reductions_never_increase_bitrate_or_fps_and_eventually_reach_the_limit():
    for height in (720, 1080):
        for fps in (30, 60, 90, 120):
            for delivered in (0.8, 2, 6, 9, 11, 16, 20, 100):
                probe = Recovery(height, fps, "ultra")
                rate = STREAMS[height][fps]["ultra"]
                while choice := probe.reduce(delivered):
                    hz, tier, scaled = choice
                    assert hz <= probe.current[0]
                    assert not scaled or scaled < height
                    new = scaled_rate(scaled, hz) if scaled else STREAMS[height][hz][tier]
                    assert new < rate
                    probe.change(*choice, 0, up=False)
                    rate = new
                assert rate == 1


def test_repeated_queue_growth_matters_even_when_fps_is_nearly_on_target():
    probe = Recovery(1080, 120, "high")
    probe.change(60, "economy", 720, 0, up=False)
    frames = [(i / 59, 6356) for i in range(48)]
    for seq, rtt in enumerate([0.09, 0.09, 0.15, 0.15], 2):
        probe.observe(seq * 24, frames, [rtt] * 24)
    assert not probe.choice
    for seq, rtt in enumerate([0.16, 0.17, 0.18], 6):
        probe.observe(seq * 24, frames, [rtt] * 24)
    assert probe.lowering and probe.choice == (60, "economy", 540)
    probe.change(*probe.choice, 4, up=False)
    assert not probe.floors


async def test_congested_viewer_changes_encoder_without_dropping_control():
    times = []
    ws = Mock(closed=False, send_bytes=AsyncMock(), close=AsyncMock())
    pending = gamecast.FrameWindow(lambda: len(times) * 0.02)
    calls = []

    async def video(sock, fps, window, size, *, bitrate):
        assert sock is ws and window is pending
        calls.append((fps, bitrate))
        if len(calls) == 1:
            for seq in range(1, 7):
                window.offer(seq, 20000, fps)
                times.append(seq)
                window.discard(seq)
            raise gamecast.PlaybackStalled
        assert not window.frames and not window.history
        ws.send_bytes.assert_awaited_once_with(bytes([7, 30]) + b"economy")

    await session.capture(ws, 120, pending, (1920, 1080), codec="av1", quality="high", av1=video)
    assert calls == [(120, 48), (30, 6)]
    ws.close.assert_not_awaited()


async def test_no_measurement_or_no_smaller_mode_preserves_stall_signal():
    ws = Mock(closed=False, send_bytes=AsyncMock(), close=AsyncMock())
    fail = AsyncMock(side_effect=gamecast.PlaybackStalled)
    await session.capture(
        ws, 30, gamecast.FrameWindow(), (1920, 1080), codec="av1", quality="economy", av1=fail
    )
    ws.close.assert_awaited_once_with(code=1013, message=b"Playback stalled")
    ws.send_bytes.assert_not_awaited()


async def test_direct_frame_requests_do_not_change_ffmpeg_blocking_mode():
    reader, writer = socket.socketpair()
    with reader, writer:
        requests = venus.FrameRequests(reader)
        requests.write(b"vxf")
        await requests.drain()
        assert reader.getblocking()
        assert writer.recv(3) == b"vxf"
        writer.sendall(b"pixels")
        assert reader.recv(6) == b"pixels"
        requests.disconnect()
        assert writer.recv(1) == b""
        requests.disconnect()


async def test_primer_is_single_use_and_reconnect_uses_fresh_keyframe(monkeypatch):
    path = "/test/gamecast.sock"
    video = RangeVideo(path)
    warm, cold = AsyncMock(), AsyncMock()
    closed = []

    @asynccontextmanager
    async def source(worker, vm, fps, args, frames, *, direct, prime, paused):
        assert not paused
        assert direct == path and prime and fps == 120
        assert args == encoding("av1", fps, 30)[0]
        assert frames == gamecast.ivf_frames
        try:
            yield SimpleNamespace(returncode=None), "packets", "credits"
        finally:
            closed.append(True)

    monkeypatch.setattr(venus, "encoder", source)
    monkeypatch.setattr(venus, "relay", warm)
    monkeypatch.setattr(venus, "video", cold)
    await video.prepare(None, "vm", fps=120, codec="av1", quality="balanced")
    for _ in range(2):
        await video.send(None, "vm", "av1", "ws", 120, set(), (1920, 1080), bitrate=30)
    warm.assert_awaited_once_with("ws", 120, set(), "packets", "credits")
    assert closed == [True]
    assert cold.await_count == 1 and cold.await_args.kwargs["direct"] == path


async def test_failed_optional_video_path_falls_back_to_vx(monkeypatch):
    video = RangeVideo("/missing/gamecast.sock")
    monkeypatch.setattr(venus, "video", send := AsyncMock())
    await video.prepare(None, "vm", fps=60, codec="av1", quality="balanced")
    assert video.key is None and video.direct is None
    await video.send(None, "vm", "av1", "ws", 60, set(), (1920, 1080), bitrate=18)
    assert send.await_count == 1 and send.await_args.kwargs["direct"] is None


async def test_rejected_primer_keeps_the_direct_transport_for_retry(monkeypatch):
    video = RangeVideo("/test/gamecast.sock")

    @asynccontextmanager
    async def fail(*args, **kwargs):
        raise gamecast.EncoderUnavailable
        yield

    monkeypatch.setattr(venus, "encoder", fail)
    await video.prepare(None, "vm", fps=60, codec="av1", quality="balanced")
    assert video.key is None and video.direct == "/test/gamecast.sock"


def test_recovery_only_counts_right_sized_samples_from_a_drawing_viewer():
    probe = Recovery(1080, 120, "high")
    assert not probe.sample(1, 8192, 300)
    probe.change(60, "economy", 360, 0, up=False)
    assert not probe.sample(2, 8192, 1.5)
    assert not probe.sample(3, 72, 2)
    for i, (micros, delay) in enumerate([(0, 0), (700, 0), (5000, 0.08), (1000, 0), (1000, 0)]):
        assert probe.sample(i, 2000, i + 2)
        assert not probe.sample(i + 1, 2000, i + 2.1)
        probe.receipt(i + 1, 2000, 1000, 0)
        assert len(probe.recent) == max(0, i - 2)
        probe.receipt(i, 2000, micros, delay)
        probe.receipt(i, 2000, micros, delay)
        assert not probe.choice
    assert list(probe.recent) == [0, 16, 16]
    for i in range(2):
        assert probe.sample(i, 2000, i + 7)
        probe.receipt(i, 2000, 1000, 0.003)
    assert probe.choice == (120, "economy", 900)
    probe.change(*probe.choice, 9, up=True)
    assert not probe.recent and not probe.choice
    probe.change(60, "economy", 360, 12, up=False)
    assert not probe.sample(200, 2000, 20)
    assert probe.sample(201, 2000, 30)
    probe.change(60, "economy", 720, 32, up=True)
    assert probe.sample(300, 4000, 34)


def test_measured_link_recovery_can_bypass_a_failed_upgrade_cooldown():
    probe = Recovery(1080, 120, "high")
    probe.change(*probe.target, 1, up=True)
    probe.change(60, "economy", 360, 2, up=False, delivered=2)
    assert probe.backoff == 10

    def sample(seq, micros):
        assert probe.sample(seq, 10_000, 4 + 0.25 * seq)
        probe.receipt(seq, 10_000, micros, 0)

    # Fast delivery alone may just be a decoder that cannot handle the
    # chosen rate. A few overoptimistic readings also cannot override it.
    for seq in range(5):
        sample(seq, 1000)
    assert not probe.choice
    for seq in range(5, 10):
        sample(seq, 40_500)
    for seq in range(10, 15):
        sample(seq, 24_000)
    assert not probe.choice
    for seq in range(15, 18):
        sample(seq, 1000)
    assert not probe.choice
    sample(18, 1000)
    assert probe.choice == probe.target
    assert not probe.backoff


def test_recovery_respects_user_ceiling_and_picture_ladder():
    probe = Recovery(1080, 60, "balanced")
    probe.change(60, "economy", 360, 0, up=False)
    assert probe.improve(1.7) is None
    assert probe.improve(2.4) == (60, "economy", 540)
    assert probe.improve(7) == (60, "economy", 900)
    assert probe.improve(13) == (60, "economy", None)
    assert probe.improve(200) == (60, "balanced", None)
    for height in (720, 1080):
        probe = Recovery(height, 30, "economy")
        probe.change(30, "economy", 360, 0, up=False)
        assert probe.improve(48) == (30, "economy", None)


def test_recovery_waits_for_outstanding_sample_and_requires_sustained_headroom():
    probe = Recovery(1080, 120, "high")
    probe.change(60, "economy", 360, 0, up=False)
    assert probe.sample(1, 8192, 2)
    assert not probe.sample(2, 8192, 2.25)
    probe.receipt(1, 8192, 1000, 0)
    for seq in range(2, 6):
        assert not probe.choice
        assert probe.sample(seq, 8192, 2 + 0.25 * (seq - 1))
        probe.receipt(seq, 8192, 1000, 0)
    assert probe.choice == probe.target
    probe.change(60, "economy", 720, 3, up=True)
    assert not probe.sample(1, 8192, 3.2)
    assert probe.sample(2, 8192, 3.5)
    probe.change(60, "economy", 360, 4, up=False)
    assert not probe.sample(1, 8192, 14)


async def test_recovered_bandwidth_restores_the_target_without_changing_preferences():
    now = 0
    pending = gamecast.FrameWindow(lambda: now)
    ws = Mock(closed=False, send_bytes=AsyncMock())
    remember = Mock()
    choices = []

    async def source(sock, fps, window, size, **settings):
        nonlocal now
        choices.append((fps, settings))
        if len(choices) == 1:
            for i in range(5):
                window.offer(i, 12500, fps)
                now += 0.05
                window.discard(i)
            raise gamecast.PlaybackStalled
        if len(choices) == 2:

            async def frames():
                nonlocal now
                for i in range(6):
                    now += 2
                    yield bytes(12000)
                    window.discard(i + 1, 1300)

            await gamecast.send_frames(sock, fps, window, frames())
            pytest.fail("an old dependent frame was sent")
        assert not window.frames and not window.history
        assert not window.recovery.sample(2, 10000, now + 90)

    await session.capture(
        ws,
        120,
        pending,
        (1920, 1080),
        codec="av1",
        quality="high",
        av1=source,
        on_tune=remember,
        prefer_motion=True,
    )
    assert choices == [(120, {"bitrate": 48}), (60, {"height": 360, "bitrate": 1}), (120, {"bitrate": 48})]
    packets = [item.args[0] for item in ws.send_bytes.await_args_list]
    assert packets.count(b"\x0c") == 5 and packets[-1] == bytes([11, 120]) + b"high"
    remember.assert_not_called()
