"""A loopback-only library with its own disposable game VMs and private bookmark."""

import asyncio
import os
import secrets
import signal
import socket
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from aiohttp import web

from tools.launcher import identity, server, vm_check
from tools.launcher.library import PLAY, RUNTIME, Library, write
from tools.launcher.standby import GAMES, Standby


class NoDesktop:
    """Do not read, start or control any real host desktop, including during cleanup."""

    def __init__(self):
        self.lock = asyncio.Lock()

    def current(self):
        return None


def personal_game_active():
    # systemd creates RuntimeDirectory before the service writes state.json
    # and keeps it through cleanup. Avoid opening another player's state.
    return (
        (PLAY / "current.json").exists()
        or any((RUNTIME / f"virtax-{game}").is_dir() for game in GAMES)
        or any(RUNTIME.glob("virtax-win-*/"))
        or any(RUNTIME.glob("virtax-vm-*/"))
        or any(RUNTIME.glob(f"{identity.PREFIX}*/"))
    )


def other_disposable_active(owned=()):
    return any(
        path.name not in owned
        for pattern in ("virtax-*-test-*/", "virtax-*-demo-*/")
        for path in RUNTIME.glob(pattern)
    )


def check_idle():
    if personal_game_active() or other_disposable_active():
        raise RuntimeError(
            "End the current game and release reserved VMs before opening an isolated library."
        )


async def wait_for(vm, phase, seconds=20):
    async with asyncio.timeout(seconds):
        while (current := vm.state()["phase"]) != phase:
            if current == "failed" and phase != "off":
                raise RuntimeError(f"VM preparation failed, check journalctl --user -u {vm.unit}.service")
            await asyncio.sleep(0.04)


async def release(vm):
    if session := vm.state()["session"]:
        await vm.end(session["sid"], release=True)
    if vm.state()["phase"] not in ("off", "releasing"):
        await vm.disable(vm.state()["ticket"])
    await wait_for(vm, "off", 190)


@asynccontextmanager
async def isolated(games, *, windows=(), port=0, demo=False):
    check_idle()
    tag = "demo" if demo else "test"
    with (
        tempfile.TemporaryDirectory(prefix=f"gaming-{tag}-", dir=RUNTIME if demo else None) as folder,
        socket.socket() as sock,
    ):
        path = Path(folder)
        catalog = Library(path / "library.json", path / "shelf.json")
        write(
            catalog.config,
            {
                "apps": [],
                "computer": "Studio",
                "virtax_windows": list(windows),
                **{"virtax_" + k: True for k in games},
            },
        )
        enabled = server.configured_games(*catalog.load()[:2], config=catalog.config)
        units = {
            k: Standby(
                f"virtax-{k}-{tag}-" + secrets.token_hex(5),
                game=k,
                config=catalog.config,
                owner_pid=os.getpid(),
            )
            for k in (vm.game for vm in enabled)
        }
        sock.bind(("127.0.0.1", port))
        port = sock.getsockname()[1]
        token = secrets.token_urlsafe(32)
        app = server.application(port, token, library=catalog, sessions=NoDesktop(), standby=units.values())
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=4)
        await runner.setup()
        try:
            await web.SockSite(runner, sock).start()
            yield port, f"http://127.0.0.1:{port}/#{token}", units, path
        finally:
            try:
                await runner.cleanup()
            finally:
                await asyncio.gather(*(release(vm) for vm in units.values()))


async def run(args):
    games = [args.game] if args.game else GAMES
    status = await asyncio.to_thread(vm_check.run, games, probe=args.check, check_library=False)
    if status or args.check:
        return status
    loop = asyncio.get_running_loop()
    done = asyncio.Event()
    signals = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    original = {sig: signal.getsignal(sig) for sig in signals}
    for sig in signals:
        loop.add_signal_handler(sig, done.set)
    try:
        async with isolated(games, port=args.port, demo=True) as (_, url, units, path):
            link = path / "link"
            with link.open("x") as file:
                os.fchmod(file.fileno(), 0o600)
                file.write(url.replace("/#", "/?view=vm#") + "\n")
            if not args.no_preload:
                print("Preloading your games…", flush=True)
                results = await asyncio.gather(
                    *(vm.enable() for vm in units.values()), return_exceptions=True
                )
                for result in results:
                    if isinstance(result, BaseException):
                        raise result
            print(f"Open the private link stored in {link}", flush=True)
            print("Press Ctrl+C to close this library and discard its games.", flush=True)
            await done.wait()
            link.unlink(missing_ok=True)
            print("Closing the temporary VMs…", flush=True)
    finally:
        for sig, handler in original.items():
            loop.remove_signal_handler(sig)
            signal.signal(sig, handler)
    return 0
