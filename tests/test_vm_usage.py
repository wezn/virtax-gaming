"""Only an actively subscribed viewer can read the guest counters."""

import asyncio
import struct
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import WSMessage, WSMsgType

from tools import gamecast
from tools.launcher.usage import Usage
from tools.launcher.vm_service import VMService


def test_guest_usage_is_an_interval_and_resets_when_the_panel_closes():
    usage = Usage()
    usage.select(True)
    assert usage.packet("80 200 2097152 1048576\n") == struct.pack("<BBH", 13, 255, 1024)
    usage.select(True)
    assert usage.packet("90 240 2097152 524288") == struct.pack("<BBH", 13, 25, 1536)
    assert usage.packet("90 240 2097152 0")[1] == 255
    assert usage.packet("3 20 2097152 0")[1] == 255
    usage.select(False)
    usage.select(True)
    assert usage.packet("100 300 393216 262144") == struct.pack("<BBH", 13, 255, 128)


@pytest.mark.parametrize(
    "bad", ["-1 20 0 0", "1 0 0 0", "1 3 0 0", "1 3 300 301", "guest text", "1 3 9999999999 2"]
)
def test_no_invalid_or_private_guest_output_reaches_the_wire(bad):
    with pytest.raises(ValueError):
        Usage().packet(bad)


async def test_subscription_messages_do_not_inject_keys_or_forward_commands():
    async def incoming():
        for text in ('["usage",true]', '["usage",false]', '["key","Space",true]'):
            yield WSMessage(WSMsgType.TEXT, text, "")

    controls, enabled = Mock(), Mock()
    await gamecast.receive(incoming(), controls, gamecast.FrameWindow(), on_usage=enabled)
    assert [call.args for call in enabled.call_args_list] == [(True,), (False,)]
    controls.event.assert_called_once_with(["key", "Space", True])


async def test_guest_probes_are_optional_and_cannot_end_play(tmp_path):
    toggle, stop = asyncio.Event(), asyncio.Event()

    async def stream(ws, *, on_usage, **settings):
        await toggle.wait()
        on_usage(True)
        await stop.wait()

    sampled = asyncio.Event()

    async def usage():
        sampled.set()
        raise OSError("counter unavailable")

    machine = SimpleNamespace(stream=stream, usage=AsyncMock(side_effect=usage))
    room = VMService(tmp_path, "1234567890abcdef", machine)
    ws = SimpleNamespace(send_bytes=AsyncMock(), closed=False)
    task = asyncio.create_task(room.supervise(ws))
    try:
        await asyncio.sleep(0)
        machine.usage.assert_not_called()
        toggle.set()
        await asyncio.wait_for(sampled.wait(), 2)
        assert not task.done()
        ws.send_bytes.assert_not_called()
    finally:
        stop.set()
        await task
