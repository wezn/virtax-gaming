"""Optional systemd socket integration without touching the host's service manager."""

import asyncio
import os
import secrets
import socket

import pytest

from serve import supervisor


@pytest.mark.parametrize("abstract", [False, True])
async def test_service_protocol(abstract, tmp_path, monkeypatch):
    path = ("@ptm-" + secrets.token_hex(10)) if abstract else str(tmp_path / "notify")
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as server:
        server.bind(path.replace("@", "\0", 1) if abstract else path)
        server.setblocking(False)
        monkeypatch.setenv("NOTIFY_SOCKET", path)
        monkeypatch.setenv("WATCHDOG_USEC", "150000")
        monkeypatch.setenv("WATCHDOG_PID", str(os.getpid()))
        stop = asyncio.Event()

        async def read():
            return await asyncio.wait_for(asyncio.get_running_loop().sock_recv(server, 1024), 2)

        supervisor.notify("READY=1\nSTATUS=Studio ready on loopback")
        assert (await read()).startswith(b"READY=1\n")
        task = asyncio.create_task(supervisor.watchdog(stop))
        try:
            assert await read() == b"WATCHDOG=1"
            assert await read() == b"WATCHDOG=1"
        finally:
            stop.set()
            await task
        supervisor.notify("STOPPING=1")
        assert await read() == b"STOPPING=1"
        monkeypatch.setenv("WATCHDOG_PID", str(os.getpid() + 1))
        await asyncio.wait_for(supervisor.watchdog(asyncio.Event()), timeout=1)
        with pytest.raises(BlockingIOError):
            server.recv(1024)


async def test_optional_supervisor(monkeypatch):
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    monkeypatch.delenv("WATCHDOG_USEC", raising=False)
    supervisor.notify("READY=1")
    await asyncio.wait_for(supervisor.watchdog(asyncio.Event()), timeout=1)
    monkeypatch.setenv("NOTIFY_SOCKET", "@ptm-missing-" + secrets.token_hex(10))
    supervisor.notify("READY=1")
