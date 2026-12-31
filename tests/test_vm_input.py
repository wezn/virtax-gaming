"""Timing guardrails for synthetic browser-to-game probes."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp import WSMsgType

from tools.launcher import vm_input


def test_nearest_rank_and_jitter():
    assert vm_input.distribution(range(1, 101)) == {
        "p50": 50.5,
        "p95": 95,
        "p99": 99,
        "jitter_p95_minus_p50": 44.5,
    }


async def test_probe_preserves_forwarding_and_collects_only_timing(monkeypatch):
    ticks = iter(range(10))
    monkeypatch.setattr(vm_input, "clock", lambda: next(ticks))
    relay = vm_input.Relay()
    target = AsyncMock()
    packets = ['["move",64,0]', '["key","Space",true,1]', '["ping"]', '["ack",1]']

    async def messages():
        for data in packets:
            yield SimpleNamespace(type=WSMsgType.TEXT, data=data)

    source = AsyncMock()
    source.__aiter__.side_effect = messages
    await relay.trace(source, target, None)
    source.send_bytes.assert_awaited_once_with(b"\x06")
    assert [call.args[0] for call in target.send_str.await_args_list] == [
        packets[0],
        packets[1],
        packets[3],
    ]
    assert relay.inputs == [{"relay": 0, "forwarded": 1}, {"relay": 2, "forwarded": 3}]

    async def video():
        for data in [b"\x01\x02\x01\x00\x00", b"\x08\x03\x01\x00\x00", b"\x02\x00"]:
            yield SimpleNamespace(type=WSMsgType.BINARY, data=data)

    source.__aiter__.side_effect = video
    await relay.trace(source, target, SimpleNamespace(frame=lambda data: data), video=True)
    assert relay.video == {258: 4, 259: 5}
    assert target.send_bytes.await_count == 3


def test_sweep_skips_missing_pictures_and_does_not_count_repeated_draws():
    steps = [{"position": x, "sent": i * 10} for i, x in enumerate([64, 192, 320, 64])]
    pictures = [
        {"position": 64, "packet": 5, "draw": 8},
        {"position": 64, "packet": 11, "draw": 12},
        {"position": 320, "packet": 24, "draw": 25},
        {"position": 64, "packet": 37, "draw": 39},
    ]
    result = vm_input.match_frames(steps, pictures)
    assert [r.get("draw") for r in result] == [8, None, 25, 39]
