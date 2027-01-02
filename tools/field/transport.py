"""Start one test host. No public listener, network discovery or host key enrollment."""

import asyncio
import json
import os
import re
import shlex
import sys
import tempfile
from pathlib import Path

from .timing import Invalid


class Failed(Exception):
    """Fixed categories only. Do not display exception details from the network."""


def remote_command(control):
    target = os.getenv("VIRTAX_FIELD_SSH", "")
    path = os.getenv("VIRTAX_FIELD_ROOT", "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,120}", target) or not re.fullmatch(
        r"/[A-Za-z0-9_./-]+", path
    ):
        raise Failed("configuration")
    command = "cd " + shlex.quote(path) + " && exec .build/field-host"
    return [
        "ssh",
        "-T",
        "-x",
        "-a",
        "-S",
        control,
        "-M",
        "-o",
        "ControlPersist=no",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "GatewayPorts=no",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ServerAliveInterval=10",
        target,
        command,
    ]


async def forward(control, target, port):
    if type(port) is not int or not 1024 <= port <= 65535:
        raise Invalid("unexpected test port")
    # The WebSocket Host and Origin must match the tenant's exact port.
    # Ask only our new, private control socket. Never touch an existing master.
    proc = await asyncio.create_subprocess_exec(
        "ssh",
        "-F",
        os.devnull,
        "-S",
        control,
        "-O",
        "forward",
        "-o",
        "GatewayPorts=no",
        "-L",
        f"127.0.0.1:{port}:127.0.0.1:{port}",
        target,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    if await proc.wait():
        raise Failed("forward")


async def read(proc):
    raw = await proc.stdout.readline()
    if not raw:
        raise Failed("connection")
    packet = json.loads(raw)
    if "error" in packet:
        raise Failed("refused" if packet["error"] == "refused" else "host")
    return packet


async def session(job, measure, *, remote=False, lock=None, wait=0):
    with tempfile.TemporaryDirectory(prefix="vxf-", dir="/tmp") as tmp:
        control = str(Path(tmp) / "ctl")
        if remote:
            command = remote_command(control)
        else:
            command = [sys.executable, "-m", "tools.field.host", "--wait", str(wait)]
            if lock is not None:
                command.extend(["--lock", str(lock)])
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=32 << 20,
        )
        try:
            proc.stdin.write((json.dumps(job) + "\n").encode())
            await proc.stdin.drain()
            private = await read(proc)
            if remote:
                await forward(control, command[-2], private["port"])
            async with asyncio.timeout(job["seconds"] + 60):
                view = await measure(job, private)
            proc.stdin.write(b"done\n")
            await proc.stdin.drain()
            host = await read(proc)
            if await proc.wait():
                raise Failed("cleanup")
            return view, host
        finally:
            # Closing the pipe, even if interrupted halfway through a request,
            # makes the server tear down the session inside its own lock.
            proc.stdin.close()
            await proc.communicate()
