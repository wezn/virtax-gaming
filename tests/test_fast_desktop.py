"""A higher desktop rate requires an offer and an explicit AV1 request."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from tools import gamecast
from tools.launcher import desktop_video, session
from tools.launcher.quality import (
    FAST_DESKTOP,
    RATES,
    STREAMS,
    Recovery,
    desktop_rates,
    options,
    reduce_rate,
    scaled_rate,
)


@pytest.mark.parametrize("height", FAST_DESKTOP)
def test_only_an_opted_in_host_viewer_can_reach_the_extra_rate(height):
    base = max(STREAMS[height])
    for fps, tiers in FAST_DESKTOP[height].items():
        assert fps not in RATES[height] and fps not in STREAMS[height]
        assert base < fps <= 255
        assert tuple(tiers) == tuple(RATES[height][base])
        assert sorted(set(tiers.values())) == list(tiers.values())
        for codec in ("av1", "av1-10"):
            query = {"codec": codec, "fps": str(fps), "fast": "1", "quality": "ultra"}
            result = options(query, height, base, fast_desktop=True)
            assert result == {**query, "fps": fps}
            assert options(query, height, base)["fps"] == base
            assert options(query, height, base, virtual=True, fast_desktop=True)["fps"] == base
            for invalid in (
                {"fast": "true"},
                {"fast": None},
                {"codec": None},
                {"codec": "h264"},
                {"codec": "h264-52"},
                {"codec": "unknown"},
                {"fps": f"0{fps}"},
                {"fps": None},
            ):
                response = options({**query, **invalid}, height, fps, fast_desktop=True)
                assert response["fps"] == base and "fast" not in response
        args = gamecast.av1(fps, "bgr0", size=(height * 16 // 9, height), bitrate=tiers["ultra"])
        assert args[args.index("-level") + 1] == "5.1"
        assert args[args.index("-tier") + 1] == "1"
        assert int(args[args.index("-maxrate") + 1][:-1]) <= 100
        assert "-highbitdepth" not in args


@pytest.mark.parametrize("height", FAST_DESKTOP)
async def test_explicit_connection_presets_and_legacy_retry(height, monkeypatch):
    monkeypatch.setattr(session.asyncio, "sleep", AsyncMock())
    base = max(STREAMS[height])
    size = height * 16 // 9, height
    ws = Mock(closed=False, send_bytes=AsyncMock())
    for fps, tiers in FAST_DESKTOP[height].items():
        for codec, fast in (("h264", "1"), ("av1", None), ("av1-10", "0")):
            window = gamecast.FrameWindow()
            await session.capture(
                ws,
                base,
                window,
                size,
                codec=codec,
                rates=desktop_rates(height, codec, fast),
                quality="high",
                h264=AsyncMock(),
                av1=AsyncMock(),
            )
            window.request(fps, "ultra")
            assert not window.selection
        window = gamecast.FrameWindow()
        encode = AsyncMock(side_effect=[gamecast.EncoderUnavailable, None])
        cpu = AsyncMock()
        await session.capture(
            ws,
            fps,
            window,
            size,
            codec="av1",
            rates=desktop_rates(height, "av1", "1"),
            quality="high",
            av1=encode,
            h264=cpu,
            prefer_motion=True,
        )
        assert [call.args[1] for call in encode.await_args_list] == [fps, base]
        assert [call.kwargs["bitrate"] for call in encode.await_args_list] == [
            tiers["high"],
            RATES[height][base]["high"],
        ]
        ws.send_bytes.assert_awaited_once_with(bytes([7, base]) + b"high")
        cpu.assert_not_awaited()
        assert window.recovery.target == (base, "high", None)
        assert window.recovery.rates == STREAMS[height]
        assert not window.large_frames
        window.request(fps, "ultra")
        assert window.selection == (fps, "ultra")


@pytest.mark.parametrize("height,fps", [(h, f) for h in FAST_DESKTOP for f in FAST_DESKTOP[h]])
async def test_fast_network_reduction_and_manual_restore_keep_the_same_window(height, fps):
    rates = STREAMS[height] | FAST_DESKTOP[height]
    size = height * 16 // 9, height
    tiers = rates[fps]
    for quality, goal in tiers.items():
        for speed in (0.1, 5, 10, 25, 40, 70, 150):
            lower = reduce_rate(height, fps, quality, speed, rates=rates)
            assert lower and lower[0] <= fps and rates[lower[0]][lower[1]] < goal
    ws = Mock(closed=False, send_bytes=AsyncMock())
    pending = gamecast.FrameWindow()
    pending.goodput = AsyncMock(return_value=8)
    attempts = []

    async def encode(sock, hz, window, dimensions, **kwargs):
        assert sock is ws and pending is window and dimensions == size
        attempts.append((hz, kwargs.get("height"), kwargs["bitrate"]))
        assert window.large_frames == (kwargs.get("height") is None)
        if len(attempts) == 2:
            window.request(fps, "high")
        if len(attempts) < 3:
            raise gamecast.PlaybackStalled

    await session.capture(
        ws, fps, pending, size, codec="av1", rates=rates, quality="high", av1=encode, prefer_motion=True
    )
    assert attempts == [(fps, None, tiers["high"]), (60, 1080, 6), (fps, None, tiers["high"])]
    assert [call.args[0] for call in ws.send_bytes.await_args_list] == [
        b"\x0a" + (1080).to_bytes(2, "little") + bytes([6, 60]),
        bytes([11, fps]) + b"high",
    ]


@pytest.mark.parametrize("height", FAST_DESKTOP)
def test_recovery_stays_inside_the_negotiated_table_and_can_return_to_native(height):
    rates = desktop_rates(height, "av1-10", "1")
    fps = max(rates)
    for quality, initial in rates[fps].items():
        for delivered in (0.1, 2, 5, 8, 12, 15, 21, 31, 39, 60, 120, 300):
            current = initial
            recovery = Recovery(height, fps, quality, rates=rates)
            while selection := recovery.reduce(delivered):
                hz, tier, scaled = selection
                new = scaled_rate(scaled, hz) if scaled else rates[hz][tier]
                assert new < current and hz <= recovery.current[0]
                assert hz in rates and (not scaled or scaled < height)
                recovery.change(*selection, 0, up=False)
                assert recovery.improve(initial) == (fps, quality, None)
                current = new
            assert current == 1

    # Reconnect from a viewer that does not opt in, even at the same height.
    ordinary = Recovery(height, max(STREAMS[height]), "high")
    ordinary.change(30, "economy", 720, 0, up=False)
    assert ordinary.improve(1000)[0] < fps


@pytest.mark.parametrize("height", FAST_DESKTOP)
async def test_warmup_and_recovery_use_the_same_rates_as_the_active_desktop(height, monkeypatch):
    size = height * 16 // 9, height
    rates = desktop_rates(height, "av1-10", "1")
    fps = max(rates)
    window = gamecast.FrameWindow()
    server = Mock(closed=False, send_bytes=AsyncMock())
    calls = []

    async def windows(ws, hz, *, size, capture):
        await capture(ws, hz, window, size)

    async def prepare(self, *, codec, fps, quality, scaled, size, rates):
        assert codec == "av1-10"
        assert rates[fps][quality] == FAST_DESKTOP[height][fps][quality]
        calls.append(("warm", fps, rates[fps][quality]))

    async def deliver(self, codec, ws, hz, pending, desktop, *, bitrate):
        assert desktop == size and ws is server and pending is window
        assert window.recovery.rates == rates
        calls.append(("live", hz, bitrate))
        if len(calls) == 1:
            window.request(fps, "high")
            assert not window.changing()
            await asyncio.sleep(0)
            assert window.changing()
            raise gamecast.PlaybackStalled

    monkeypatch.setattr(gamecast, "windows", windows)
    monkeypatch.setattr(desktop_video.DesktopVideo, "prepare", prepare)
    monkeypatch.setattr(desktop_video.DesktopVideo, "send", deliver)
    await desktop_video.stream(server, size, fps=fps, quality="balanced", codec="av1-10", fast="1")
    assert calls == [
        ("live", fps, rates[fps]["balanced"]),
        ("warm", fps, rates[fps]["high"]),
        ("live", fps, rates[fps]["high"]),
    ]
    server.send_bytes.assert_awaited_once_with(bytes([11, fps]) + b"high")


def test_two_slow_pictures_only_count_with_a_growing_queue_on_a_fast_native_stream():
    draws = [(i / 60, 75_000) for i in range(22)]
    draws += [(draws[-1][0] + delay, 75_000) for delay in (0.05, 0.11)]

    def observe(*, fps=60, scaled=None, trip=0.1, idle=0):
        rates = desktop_rates(2160, "av1", "1")
        recovery = Recovery(2160, fps, "balanced", rates=rates)
        if scaled:
            recovery.change(fps, "economy", scaled, 0, up=False)
        recovery.falling(draws, [0.01] * 23 + [trip], [0] * 23 + [idle])
        return recovery.choice

    assert observe() == (60, "economy", 1080)
    assert not observe(fps=30)
    assert not observe(scaled=1440)
    assert not observe(trip=0.06)
    assert not observe(idle=0.02)


@pytest.mark.parametrize("receipt", [True, False])
async def test_wait_for_one_large_picture_while_a_smaller_stream_starts(receipt):
    now = 1.0
    window = gamecast.FrameWindow(lambda: now)
    window.recovery = Recovery(2160, 60, "balanced", rates=desktop_rates(2160, "av1", "1"))
    window.switch_ready = lambda *choice: False
    window.large_frames = True
    for seq in range(1, 5):
        window.offer(seq, 75_000, 60)
        now += 0.016
        window.discard(seq)
    window.recovery.choice = 60, "economy", 1080
    window.recovery.lowering = True
    window.offer(5, 75_000, 60)

    async def wait(seconds):
        nonlocal now
        assert seconds == pytest.approx(window.LARGE_FLOW_SECONDS)
        assert list(window.frames) == [5]
        if receipt:
            now += 0.1
            window.discard(5)
        return receipt

    window.receipt = wait
    if receipt:
        await window.submit(6, 75_000, 60)
        assert list(window.frames) == [6] and window.inflight == 75_000
    else:
        with pytest.raises(gamecast.PlaybackStalled):
            await window.submit(6, 75_000, 60)
        assert list(window.frames) == [5]


async def test_ordinary_tune_disables_the_large_frame_wait_and_tuning_back_restores_it():
    window = gamecast.FrameWindow()
    window.goodput = AsyncMock(return_value=None)
    seen = []

    async def encode(ws, hz, pending, size, **kwargs):
        seen.append((hz, pending.large_frames))
        if len(seen) <= 2:
            pending.request(30 if hz == 60 else 60, "balanced")
            raise gamecast.PlaybackStalled

    await session.capture(
        Mock(closed=False, send_bytes=AsyncMock()),
        60,
        window,
        (3840, 2160),
        codec="av1",
        rates=desktop_rates(2160, "av1", "1"),
        quality="balanced",
        prefer_motion=True,
        av1=encode,
    )
    assert seen == [(60, True), (30, False), (60, True)]


def test_keep_full_hd_motion_when_native_1440p120_no_longer_fits():
    recovery = Recovery(1440, 120, "balanced", rates=desktop_rates(1440, "av1", "1"))
    assert recovery.reduce(24) == (120, "economy", 1080)
    assert scaled_rate(1080, 120) == 16
    assert recovery.reduce(17) == (120, "economy", 900)
    recovery.change(120, "economy", 720, 1, up=False)
    assert recovery.improve(18) == (120, "economy", 1080)
    assert recovery.improve(25) == (120, "economy", None)
    assert recovery.improve(70) == (120, "balanced", None)
    assert Recovery(1080, 120, "economy").reduce(17) == (120, "economy", 900)


@pytest.mark.parametrize("height,fps", [(1440, 120), (2160, 60)])
async def test_limit_old_pictures_during_a_viewer_rate_reduction(height, fps):
    now = 1.0
    window = gamecast.FrameWindow(lambda: now)
    window.large_frames = True
    window.presets = {(fps // 2, "balanced")}
    window.switch_ready = Mock(return_value=False)
    window.offer(1, 45_000, fps)
    now += 0.01
    window.discard(1)
    window.request(fps // 2, "balanced")
    await window.submit(2, 45_000, fps)
    await window.submit(3, 45_000, fps)
    assert list(window.frames) == [2, 3]

    async def receipt(seconds):
        nonlocal now
        assert seconds == pytest.approx(window.LARGE_FLOW_SECONDS)
        now += 0.04
        window.discard(2)
        return True

    window.receipt = receipt
    await window.submit(4, 45_000, fps)
    assert list(window.frames) == [3, 4]
    window.switch_ready.return_value = True
    with pytest.raises(gamecast.PlaybackStalled):
        await window.submit(5, 45_000, fps)
    assert list(window.frames) == [3, 4]


def test_only_resizing_a_fast_1440p_capture_uses_extra_filter_threads():
    def args(height, fps, scaled, codec="av1"):
        size = height * 16 // 9, height
        return desktop_video.encoding(codec, fps, size, 16, height=scaled)[0]

    def workers(*values):
        flags = args(*values)
        return flags[flags.index("-filter_threads") + 1]

    assert workers(1440, 120, 1080) == "6"
    assert workers(1440, 120, 720, "av1-10") == "6"
    assert "-filter_threads" not in args(1440, 120, None)
    assert workers(1440, 60, 1080) == workers(1080, 120, 900) == "3"
    assert workers(1440, 60, 1080, "h264") == "3"
