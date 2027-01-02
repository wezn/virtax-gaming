"""Local listener for the private player service. Never replace an existing socket."""

import errno
import fcntl
import os
import re
import socket
import ssl
import stat
from contextlib import contextmanager

from tools.launcher.local_files import directory, private, private_entry

LOCK = "players.lock"
SOCKET = "players.sock"
STAMP = re.compile(rb"players[.]sock [0-9]+ [0-9]+ [0-9]+\n")


def options(config):
    """Check the listener without binding an address or changing runtime files."""
    listen = config.get("listen", {})
    if not isinstance(listen, dict):
        raise ValueError("Check listen in accounts.json.")
    if listen.get("socket") is True:
        return None
    cert, key = listen.get("certificate"), listen.get("key")
    if not all(isinstance(item, str) and item for item in (cert, key)):
        raise ValueError("Set listen.certificate and listen.key, or listen.socket for an HTTPS proxy")
    port = listen.get("port", 8446)
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("Use an unprivileged listen.port")
    host = listen.get("host", "127.0.0.1")
    if not isinstance(host, str) or not host.strip():
        raise ValueError("Set listen.host or omit it to listen on loopback.")
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    try:
        # An unattended check must never open a password prompt.
        context.load_cert_chain(cert, key, password=lambda: b"")
    except (OSError, ValueError):
        raise ValueError("Check the player service TLS certificate and key.") from None
    return {"host": host, "port": port, "ssl_context": context}


@contextmanager
def exclusive(state):
    """Use the original service lock. Older versions left this file empty."""
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with directory(state) as parent:
        private(parent)
        private_entry(parent, LOCK)
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(LOCK, flags, 0o600, dir_fd=parent), "r+b", buffering=0) as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("The player server is already running.") from None
            current = private_entry(parent, LOCK)
            if not current or not os.path.samestat(current, os.fstat(lock.fileno())):
                raise OSError("Player lock changed.")
            previous = lock.read(128)
            if current.st_size != len(previous) or (previous and not STAMP.fullmatch(previous)):
                raise OSError("Unrecognized player lock.")
            yield lock, previous


def stamp(folder):
    try:
        info = os.stat(SOCKET, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if (
        not stat.S_ISSOCK(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o077
        or info.st_nlink != 1
    ):
        return None
    return f"{SOCKET} {info.st_dev} {info.st_ino} {info.st_ctime_ns}\n".encode()


@contextmanager
def bind(tls, runtime, state):
    with exclusive(state) as (lock, previous):
        if tls is not None:
            yield tls
            return

        # asyncio can unlink an existing Unix socket when given a path.
        # Bind our own socket relative to the verified runtime directory.
        root = runtime / "virtax-gaming"
        root.mkdir(mode=0o700, exist_ok=True)
        with directory(root) as folder, socket.socket(socket.AF_UNIX) as sock:
            private(folder)
            address = f"/proc/self/fd/{folder}/{SOCKET}"
            # After an unclean exit only reclaim our own recorded inode,
            # with the service lock held and no server accepting connections.
            if previous and stamp(folder) == previous:
                with socket.socket(socket.AF_UNIX) as probe:
                    probe.setblocking(False)
                    if probe.connect_ex(address) == errno.ECONNREFUSED and stamp(folder) == previous:
                        os.unlink(SOCKET, dir_fd=folder)
            sock.bind(address)
            owned = stamp(folder)
            if not owned:
                raise PermissionError("Expected a private player socket.")
            try:
                lock.seek(0)
                if lock.write(owned) != len(owned):
                    raise OSError("Incomplete listener record.")
                lock.truncate()
                os.fsync(lock.fileno())
                if not os.path.samestat(os.fstat(folder), root.lstat()) or stamp(folder) != owned:
                    raise OSError("Player socket changed.")
                yield {"sock": sock}
            finally:
                if stamp(folder) == owned:
                    os.unlink(SOCKET, dir_fd=folder)
                lock.truncate(0)
