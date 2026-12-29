"""Optional systemd readiness and event-loop watchdog for the installed service."""

import asyncio
import logging
import os
import socket

log = logging.getLogger(__name__)


def notify(message):
    address = os.environ.get("NOTIFY_SOCKET", "")
    if not address.startswith(("@", "/")):
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
            client.setblocking(False)
            client.sendto(message.encode("utf-8"), address)
    except OSError:
        log.warning("Could not send service status")


async def watchdog(stop):
    interval = int(os.environ.get("WATCHDOG_USEC", "0")) / 3_000_000
    pid = os.environ.get("WATCHDOG_PID")
    if interval <= 0 or (pid and int(pid) != os.getpid()):
        return
    while not stop.is_set():
        notify("WATCHDOG=1")
        try:
            await asyncio.wait_for(stop.wait(), interval)
        except TimeoutError:
            pass
