"""The real-time relay associates inputs with the image that was actually captured."""

import asyncio

import pytest

from serve.game import PPM_HEADER
from tools import slipstream
from tools.slipstream import read_monitor, serial


@pytest.mark.parametrize("number", [1, 0x80, 0xA123, 0xFFFF, 0])
def test_serial_reads_top_left_pixels(number):
    strip = b"".join(bytes([255 if number & (1 << i) else 0]) * 3 for i in range(16))
    assert serial(PPM_HEADER + strip) == number
    luma = bytes(235 if number & (1 << i) else 16 for i in range(16))
    assert slipstream.library_serial(slipstream.LIBRARY_HEADER + luma) == number


@pytest.mark.parametrize("header,command", [(PPM_HEADER, b"P"), (slipstream.LIBRARY_HEADER, b"N")])
@pytest.mark.parametrize("fault", ["short", "header", None])
async def test_monitor_reads_into_one_buffer(tmp_path, fault, header, command):
    path = tmp_path / "monitor"
    picture = header + bytes(range(48))
    target = memoryview(bytearray(len(picture)))

    async def respond(reader, writer):
        assert await reader.readexactly(1) == command
        writer.write(b"X" if fault == "header" else picture[:1])
        await writer.drain()
        await asyncio.sleep(0)
        if fault != "short":
            writer.write(picture[1:])
            await writer.drain()
        writer.close()
        await writer.wait_closed()

    async with await asyncio.start_unix_server(respond, path=path):
        if fault:
            with pytest.raises(RuntimeError, match="Short" if fault == "short" else "format"):
                await read_monitor(path, target, header, command)
        else:
            await read_monitor(path, target, header, command)
            assert target == picture


async def test_local_hosts_and_matching_websocket_origins(monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer

    from tools import slipstream

    async def echo(engine, vm, ws):
        await ws.send_str("ready")

    monkeypatch.setattr(slipstream, "relay", echo)
    async with TestClient(TestServer(slipstream.application(None, None, 7911))) as client:
        for host in ("localhost:7911", "127.0.0.1:7911"):
            headers = {"Host": host}
            async with client.get("/", headers=headers) as page:
                assert page.status == 200
            async with client.ws_connect("/play", headers=headers, origin=f"http://{host}") as ws:
                assert await ws.receive_str() == "ready"
                await ws.receive()
            for origin in ("http://example.com", "http://localhost:7910"):
                async with client.get("/play", headers={**headers, "Origin": origin}) as response:
                    assert response.status == 403
        for host in ("example.com:7911", "localhost:7910", "localhost.example.com:7911"):
            async with client.get("/", headers={"Host": host}) as page:
                assert page.status == 403
        async with client.get(
            "/play", headers={"Host": "localhost:7911", "Origin": "http://127.0.0.1:7911"}
        ) as response:
            assert response.status == 403
