"""Virtax Gaming. One studio per port. All listeners bind loopback."""

import argparse
import asyncio
import contextlib
import fcntl
import json
import logging
import os
import re
import shutil
import signal
import socket
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

from tools.stage import WINDOW_RUNTIMES, verify_stage

from . import (
    backup,
    ci,
    games,
    history,
    library,
    lobby,
    recovery,
    results,
    runtimes,
    staging,
    starter,
    supervisor,
    viewer,
    window,
)
from .admission import Limits, Refused
from .bundle import Bundle
from .game import ASSETS, BUILD, ROOT
from .http import Gateway
from .preview import Preview
from .room import Studio
from .sizing import POINT_GIB, RoomBudget
from .storage import GIB, LOCAL, directory, gib_setting, regular
from .virtax import HOME, OWNERS, Virtax, dependencies

# The system-Python launcher runs before the application environment loads.
# Its independent port list is checked against these commands at build time.
PORT_MODES = {
    "review",
    "save-start",
    "use-start",
    "save-check",
    "link",
    "wall",
    "share",
    "pass",
    "lobby",
    "lobby-qr",
    "list-room",
    "hide-room",
    "close-lobby",
    "pause",
    "resume",
    "rotate",
    "rekey",
    "auto-results",
    "save-end",
    "stop",
    "suspend",
    "status",
    "games",
    "stage-game",
    "staged",
    "unstage-game",
    "switch-game",
    "health",
    "check-viewer",
    "metrics",
}

CALLER = Path(os.environ.get("PTM_CALLER_DIR", os.getcwd()))


def user_path(path):
    return CALLER / Path(path).expanduser()


def port(value):
    n = int(value)
    if not 1024 <= n <= 65535:
        raise argparse.ArgumentTypeError("Choose a port from 1024 to 65535")
    return n


def origins(n):
    return {f"http://127.0.0.1:{n}", f"http://localhost:{n}"}


def url(n):
    return f"http://127.0.0.1:{n}"


def keyfile(n):
    return LOCAL / f"studio-{n}.key"


def check_build():
    if not all((BUILD / n).is_file() for n in (*ASSETS, "gate.so")):
        raise RuntimeError("Run make game before starting a session.")


def monitoring_key(path):
    if not path:
        return None
    if not regular(path) or path.stat().st_mode & 0o077 or path.stat().st_size > 128:
        raise ValueError("Use a private, owned metrics key file")
    key = path.read_text().strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", key):
        raise ValueError("Use a URL-safe, 32-byte random metrics key")
    return key


async def doctor(seats=3, *, recovering=False):
    Limits(seats=seats)
    check_build()
    print("Native game and patch present")
    print("Mesa archive", verify_stage())
    required = ("bin/virtax-virgl", "bin/virtax-gpud", "bin/vx", "guest/virgl", "token", "url")
    for item in required:
        if not (HOME / item).is_file():
            raise RuntimeError(f"Missing {HOME / item}")
    v = Virtax()
    await v.connect()
    try:
        inv = await v.api()
        node = inv["node"]
        print(node["arch"], node["kernel"], "VirGL and display enabled")
        print(len(inv["machines"]), "existing machines")
        available = node["available_kib"] * 1024
        free = shutil.disk_usage(HOME).free
        budget = RoomBudget(
            seats, gib_setting("PTM_RESERVE_GIB", 4), source=True, captures=0 if recovering else 2
        )
        print(f"Available now · {available / GIB:.1f} GiB memory · {free / GIB:.1f} GiB disk")
        phase = "Recovery" if recovering else "New room"
        print(
            f"{phase} budget for {seats} seats · {budget.memory // GIB} GiB memory · "
            f"{budget.disk // GIB} GiB disk including the reserve"
        )
        print(f"Estimated seat capacity now · {budget.capacity(available, free)}")
        budget.check(available, free)
        if free < budget.disk + POINT_GIB * GIB:
            print(f"Allow another {POINT_GIB} GiB of working space per submitted game.")
        print("This check does not boot a VM. Use ./ptm prove for an end-to-end run.")
    finally:
        await v.client.close()


async def ready_server(gateway, n):
    runner = web.AppRunner(gateway.app, access_log=None, shutdown_timeout=180)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", n).start()
    except BaseException:
        await runner.cleanup()
        raise
    return runner


def audience_origin(value):
    p = urlsplit(value)
    if (
        not re.fullmatch(r"[A-Za-z0-9.-]+(?::[0-9]{1,5})?", p.netloc)
        or p.port == 0
        or p.username
        or p.password
        or p.scheme != "https"
        or p.path not in ("", "/")
        or p.query
        or p.fragment
    ):
        raise argparse.ArgumentTypeError("Supply an https viewer origin with no path")
    return f"https://{p.hostname}" + (f":{p.port}" if p.port not in (None, 443) else "")


def forget_key(path, secret):
    if path.is_file() and path.read_text() == secret:
        path.unlink()


def publish_key(final, path, secret):
    # The lock follows the inode through the atomic rename. `clean` cannot
    # mistake a draining studio for a crashed one if its port is already free.
    current = None

    def replace(value):
        nonlocal current, secret
        tmp = tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False)
        try:
            fcntl.flock(tmp, fcntl.LOCK_EX)
            tmp.write(value)
            tmp.flush()
            Path(tmp.name).replace(path)
        except BaseException:
            tmp.close()
            Path(tmp.name).unlink(missing_ok=True)
            raise
        previous, current, secret = current, tmp, value
        if previous:
            previous.close()

    def close():
        try:
            forget_key(path, secret)
        finally:
            current.close()

    replace(secret)
    final.callback(close)
    return replace


def reap_keys(local):
    for path in local.glob("studio-*.key"):
        match = re.fullmatch(r"studio-([0-9]{4,5})\.key", path.name)
        if not match or path.is_symlink() or not 1024 <= int(match[1]) <= 65535:
            continue
        with contextlib.suppress(OSError), path.open() as f, socket.socket() as sock:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", int(match[1])))
            if os.path.samestat(path.stat(), os.fstat(f.fileno())):
                path.unlink()


@contextlib.contextmanager
def claim_port(number):
    # Keep this lock until the engine has stopped. The listener closes earlier.
    path = keyfile(number).with_suffix(".lock")
    fd = os.open(path, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("This studio is running or still closing.") from exc
        yield
    finally:
        os.close(fd)


async def service(args, saved=None):
    limits = Limits(args.seats, args.queue, args.turn_seconds, args.max_per_ip, args.ready_seconds)
    # Reuse a small number of image buffers across rounds. On a many-core GPU
    # host the default pool can retain a large allocation arena per thread.
    asyncio.get_running_loop().set_default_executor(
        ThreadPoolExecutor(max_workers=min(8, limits.seats + 2), thread_name_prefix="studio")
    )
    metrics_key = monitoring_key(getattr(args, "metrics_key_file", None))
    if limits.per_ip and not args.viewer_url:
        raise ValueError("--max-per-ip requires a dedicated --viewer-url proxy that sets X-PTM-Client-IP")
    bundle = saved.bundle() if saved else Bundle.read(args.game) if args.game else None
    if not bundle:
        check_build()
    preview = args.mode in ("play", "preview")
    recover = args.mode == "run" and args.recover
    snapshot = recovery.for_port(OWNERS, args.port) if args.mode == "run" else None
    if snapshot and not recover:
        raise RuntimeError("A protected room exists on this port. Use --recover or ./ptm recoveries.")
    catalogue = store = None
    if not saved:
        configured = await asyncio.to_thread(games.Catalogue.load, bundle, args.also_game)
        paused = recovery.for_port(OWNERS, args.port) if preview else None
        store = staging.Store(
            LOCAL, args.port, configured, suspended=paused.meta["point"]["build"] if paused else None
        )
        catalogue = await asyncio.to_thread(store.load)
        bundle = catalogue.initial(snapshot)
    if getattr(args, "check_config", False):
        with contextlib.ExitStack() as sockets:
            for listen_port in filter(None, [args.port, args.viewer_port]):
                sock = sockets.enter_context(socket.socket())
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(("127.0.0.1", listen_port))
                sock.listen()
        if not preview:
            await doctor(limits.seats, recovering=bool(snapshot))
            if bundle and bundle.window and not snapshot:
                await dependencies(bundle.window)
        if snapshot:
            await snapshot.check_game(bundle)
            if snapshot.meta["home"] != str(HOME):
                raise RuntimeError("Use the original worker for the protected room.")
        library.usage()
        print("Studio configuration valid.")
        return
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    engine = (
        Preview(bundle=bundle, fresh_boards=args.mode == "play")
        if preview
        else Virtax(bundle=bundle, restore_only=bool(saved), resume=snapshot)
    )
    key = keyfile(args.port)
    async with contextlib.AsyncExitStack() as final, engine, contextlib.AsyncExitStack() as stack:
        audience = args.viewer_url or (url(args.viewer_port) if args.viewer_port else "")
        s = Studio(
            engine,
            lifetime=args.minutes * 60,
            limits=limits,
            audience=audience,
            recovery_port=args.port if recover else None,
            catalogue=catalogue,
            build_store=store,
            lobby_file=None
            if saved
            else lobby.LobbyFile(LOCAL, args.port, audience or url(args.port), engine.label),
        )
        # A standalone archive must never expose a broadcast route, even during boot.
        s.archived = saved is not None
        await stack.enter_async_context(engine.retired.monitor())
        stack.callback(s.finish)
        stack.push_async_callback(s.close_saved)
        if args.viewer_port:
            gate = Gateway(s, origins=origins(args.viewer_port) | {audience}, viewer_only=True)
            web_guest = await ready_server(gate, args.viewer_port)
            stack.push_async_callback(web_guest.cleanup)
        private = Gateway(
            s, origins=origins(args.port), viewer_url=audience, stop=stop, metrics_key=metrics_key
        )
        studio = await ready_server(private, args.port)
        stack.push_async_callback(studio.cleanup)
        # Stop waits until listeners drain and the backend finishes teardown.
        private.publish_key = publish_key(final, key, s.secret)
        try:
            print(f"{s.engine.label} · Starting the studio on port {args.port}", flush=True)
            if sys.stdout.isatty():
                print("Open this private link on this computer. Keep it out of chat and OBS.", flush=True)
                print(f"{url(args.port)}/studio#{s.secret}", flush=True)
            else:
                print(f"Get the private creator URL with ./ptm link --port {args.port}", flush=True)
            await s.boot(saved, snapshot, monitor=True)
            if stop.is_set():
                return
            supervisor.notify("READY=1\nSTATUS=Studio ready on loopback")
            if s.room and s.room.collection.holding:
                print(
                    "Recovered expired room. Retrying the final save with viewer access closed.", flush=True
                )
            elif recover:
                print("Ready. Ctrl-C retains an open room. Use ./ptm stop to remove it.", flush=True)
            else:
                print("Ready. Press Ctrl-C to close the studio and remove its resources.", flush=True)
            async with asyncio.TaskGroup() as background:
                background.create_task(s.maintain(stop))
                background.create_task(s.ops.watch(stop))
                background.create_task(supervisor.watchdog(stop))
                await stop.wait()
                s.ops.draining = True
                supervisor.notify("STOPPING=1\nSTATUS=Closing the studio")
                s.card.hide()
                s.notify()
        finally:
            print("Closing the studio…", flush=True)
    print("Closed.", flush=True)


async def remote(args):
    key = keyfile(args.port)
    if not key.exists() or not regular(key) or key.stat().st_mode & 0o077:
        raise RuntimeError(f"No local studio on port {args.port}. Start ./ptm run first.")
    ticket = key.read_text().strip()
    base = url(args.port)
    if args.mode == "link":
        print(base + "/studio#" + ticket)
        return
    async with aiohttp.ClientSession(
        headers={"Authorization": "Bearer " + ticket}, raise_for_status=True
    ) as client:
        if args.mode in ("stage-game", "unstage-game"):
            store = staging.Store(LOCAL, args.port)
            with build_approval(store, args) as approval:
                async with client.post(
                    base + "/api/action", json=approval, allow_redirects=False, raise_for_status=False
                ) as response:
                    result = await response.json()
                    if response.status != 200 or not result.get("ok"):
                        raise RuntimeError(result.get("error", "The studio refused the build change."))
                    print("Staged" if args.mode == "stage-game" else "Unstaged", result["build"])
            return 0
        if args.mode == "rekey":
            async with client.post(
                base + "/api/rekey", json={"scope": args.scope}, allow_redirects=False
            ) as response:
                if response.status != 200 or not (await response.json()).get("ok"):
                    raise RuntimeError("Could not change studio credentials")
            if args.scope == "all":
                print("Creator and stream links changed. Use ptm link to reopen the studio.")
                print("Prior invitations, passes and lobby revoked. Live room joins are paused.")
            else:
                print("Stream link changed. Use ptm wall to update OBS.")
            return 0
        if args.mode in ("health", "metrics"):
            path = "/metrics" if args.mode == "metrics" else "/api/ops"
            async with client.get(base + path, allow_redirects=False) as r:
                if args.mode == "metrics":
                    print(await r.text(), end="")
                    return 0
                summary = await r.json()
                print(json.dumps(summary, indent=2))
                return 0 if summary["ready"] else 1
        if args.mode in ("stop", "suspend"):
            async with client.post(
                base + "/api/" + args.mode, allow_redirects=False, raise_for_status=False
            ) as response:
                result = await response.json()
                if response.status != 200 or not result.get("ok"):
                    raise RuntimeError(result.get("error", "The studio refused the shutdown request."))
            async with asyncio.timeout(200):
                while key.is_file() and key.read_text() == ticket:  # noqa: ASYNC110
                    await asyncio.sleep(0.1)
            return
        async with client.get(base + "/api/state", allow_redirects=False) as r:
            state = await r.json()
        if args.mode == "save-check":
            run = state.get("check_run")
            if not run or run["status"] not in history.COMPLETED:
                raise RuntimeError("Finish a test run in the studio before saving its report.")
            if args.id and args.id != run["id"]:
                raise RuntimeError("That test run is no longer current.")
            async with client.post(
                base + "/api/action",
                json={"op": "save-check", "id": run["id"]},
                allow_redirects=False,
                raise_for_status=False,
            ) as response:
                result = await response.json()
                if response.status != 200 or not result.get("ok"):
                    raise RuntimeError(result.get("error", "Could not save this report."))
            print("Saved test report", result["id"])
            return 0
        if args.mode in ("save-start", "use-start"):
            if not state.get("hardware") or state.get("archived") or state.get("stage") != "ready":
                raise RuntimeError("Open the GPU studio and wait for a playable game.")
            if args.mode == "save-start":
                which = "shared" if args.shared else "source"
                choices = state.get("start_options", ())
                selected = next((x for x in choices if x["which"] == which), None)
                if not selected:
                    raise RuntimeError("Choose a playable source or use --shared in a live room.")
                payload = {"op": "save-start", "label": library.start_label(args.label), **selected}
            else:
                if state["room"]:
                    raise RuntimeError("End the room before changing the start.")
                with library.open_saved(args.id) as saved:
                    frame = saved.meta["start"]["sha"]
                payload = {
                    "op": "use-save",
                    "id": args.id,
                    "which": "start",
                    "source": state["source"]["sha"],
                    "version": state["source_version"],
                    "frame": frame,
                }
            async with client.post(
                base + "/api/action",
                json=payload,
                allow_redirects=False,
                raise_for_status=False,
                timeout=1500,
            ) as response:
                result = await response.json()
                if response.status != 200 or not result.get("ok"):
                    raise RuntimeError(result.get("error", "Could not use this starting position."))
            if args.mode == "save-start":
                print("Saved start", result["id"])
            else:
                print("Source and OBS now show the saved start from", args.id)
            return 0
        if args.mode in ("auto-results", "save-end"):
            room = state.get("room")
            if not room or state.get("archived") or not (room["active"] or room["collection"]["holding"]):
                raise RuntimeError("Open a live playtest first.")
            payload = {"room": room["access"]["id"], "revision": room["collection"]["revision"]}
            if args.mode == "auto-results":
                payload.update(op="auto-results", enabled=args.setting == "on")
            else:
                payload.update(op="end", save=True, reports=[r["id"] for r in room["reports"]])
            async with client.post(
                base + "/api/action", json=payload, allow_redirects=False, raise_for_status=False
            ) as response:
                value = await response.json()
                if not value.get("ok"):
                    raise RuntimeError(value.get("error", "Could not update the current playtest."))
            if args.mode == "auto-results":
                print("Automatic batches", args.setting)
            else:
                print("Saved results", value["id"])
            return 0
        if args.mode == "games":
            options = games.choices(state)
            print(json.dumps({"selected": state["selected"], "games": options}, indent=2))
            return 0
        if args.mode == "switch-game":
            payload = games.request(state, args.build)
            async with client.post(
                base + "/api/action", json=payload, allow_redirects=False, timeout=900
            ) as r:
                if not (await r.json()).get("ok"):
                    raise RuntimeError("Could not switch games")
            print("Started build", payload["build"])
            return 0
        if args.mode == "check-viewer":
            async with client.get(base + "/health", allow_redirects=False) as r:
                expected = r.headers.get(viewer.INSTANCE)
            report = await viewer.check(
                state["viewer_url"], expected, ca_file=args.ca_file, require_https=args.require_https
            )
            if args.require_stream_view:
                # Recheck after the network probe. A link may have rotated or
                # disconnected while the viewer origin was being checked.
                async with client.get(base + "/api/ops", allow_redirects=False) as r:
                    status = await r.json()
                count = status.get("stream_views", 0)
                report.update(stream_views=count, ready=report["ready"] and status["ready"] and count > 0)
            print(json.dumps(report, indent=2))
            return 0 if report["ready"] else 1
        if args.mode == "wall":
            if "wall_key" not in state:
                raise RuntimeError("Private saved reviews cannot be broadcast.")
            print(base + "/wall#" + state["wall_key"])
        elif args.mode in ("lobby", "lobby-qr", "list-room", "hide-room", "close-lobby"):
            current = state.get("lobby")
            room = state["room"]
            if args.mode == "lobby":
                if not current:
                    async with client.post(
                        base + "/api/action", json={"op": "lobby", "action": "open"}, allow_redirects=False
                    ):
                        pass
                    async with client.get(base + "/api/state", allow_redirects=False) as r:
                        current = (await r.json()).get("lobby")
                if not current:
                    raise RuntimeError("The lobby is unavailable.")
                if args.keep and not current["kept"]:
                    operation = {"op": "lobby", "action": "keep", "lobby": current["id"]}
                    async with client.post(
                        base + "/api/action", json=operation, allow_redirects=False, raise_for_status=False
                    ) as r:
                        value = await r.json()
                        if r.status != 200 or not value.get("ok"):
                            raise RuntimeError(value.get("error", "Could not keep the lobby."))
                print((state["viewer_url"] or base) + "/lobby#" + current["key"])
            else:
                if not current:
                    raise RuntimeError("Open the stream lobby with ./ptm lobby first.")
                if args.mode == "lobby-qr":
                    action = "show-card" if args.state == "on" else "hide-card"
                else:
                    action = {"list-room": "list", "hide-room": "hide", "close-lobby": "close"}[args.mode]
                payload = {"op": "lobby", "action": action, "lobby": current["id"]}
                if action == "show-card":
                    payload["room"] = room["access"]["id"] if room else None
                if action in ("list", "hide"):
                    if not room or not room["active"]:
                        raise RuntimeError("Open a live room first.")
                    payload["room"] = room["access"]["id"]
                    if action == "list":
                        payload["invite"] = room["invite"]
                async with client.post(
                    base + "/api/action", json=payload, allow_redirects=False, raise_for_status=False
                ) as r:
                    value = await r.json()
                    if r.status != 200 or not value.get("ok"):
                        raise RuntimeError(value.get("error", "Could not update the lobby."))
        elif args.mode in ("share", "pass"):
            if state["stage"] != "ready":
                raise RuntimeError("The game is still starting")
            publish = args.mode == "share" and args.lobby
            if publish and not state.get("lobby"):
                raise RuntimeError("Open the stream lobby with ./ptm lobby first.")
            if publish and state["room"]:
                raise RuntimeError("A room is already open. Use ./ptm list-room to list it.")
            first_pass = args.mode == "pass" and not state["room"]
            if not state["room"]:
                payload = {
                    "op": "share",
                    "private": args.mode == "pass",
                    "first_pass": first_pass,
                    "version": state["source_version"],
                }
                if publish:
                    payload["list_in"] = state["lobby"]["id"]
                async with client.post(
                    base + "/api/action", json=payload, allow_redirects=False, raise_for_status=False
                ) as r:
                    result = await r.json()
                    if r.status != 200 or not result.get("ok"):
                        raise RuntimeError(result.get("error", "Could not prepare a playtest."))
            async with client.get(base + "/api/state", allow_redirects=False) as r:
                state = await r.json()
            room = state["room"]
            if not room or not room["active"]:
                raise RuntimeError("Still preparing seats")
            if publish:
                current = state.get("lobby")
                if (
                    not current
                    or not current["listed"]
                    or current["id"] != payload["list_in"]
                    or room["access"]["id"] != result.get("listed_room")
                ):
                    raise RuntimeError("The listing changed. Check the open room in the studio.")
                print((state["viewer_url"] or base) + "/lobby#" + current["key"])
                return 0
            token = room["invite"]
            if first_pass:
                if not any(p["id"] == result.get("id") for p in room["access"]["passes"]):
                    raise RuntimeError("The room or pass changed. Check Room controls in the studio.")
                token = result["pass"]
            elif args.mode == "pass":
                payload = {"op": "access", "action": "pass", "room": room["access"]["id"]}
                async with client.post(base + "/api/action", json=payload, allow_redirects=False) as r:
                    token = (await r.json())["pass"]
            if not token:
                raise RuntimeError("This room uses single-use passes. Run ./ptm pass")
            print((state["viewer_url"] or base) + "/play#" + token)
        elif args.mode in ("pause", "resume", "rotate"):
            if not state["room"] or not state["room"]["active"]:
                raise RuntimeError("Open a live room first.")
            payload = {"op": "access", "room": state["room"]["access"]["id"], "action": args.mode}
            async with client.post(base + "/api/action", json=payload, allow_redirects=False):
                pass
        else:
            state.pop("wall_key", None)
            if state.get("lobby"):
                state["lobby"].pop("key", None)
            if state["room"]:
                state["room"].pop("invite", None)
            print(json.dumps(state, indent=2))


def build_approval(store, args):
    return (
        store.prepare(source=args.game) if args.mode == "stage-game" else store.prepare(remove=args.build)
    )


async def recover_results(identifier, directory_hint=None):
    """Use only a stopped studio's private journal. Never contact the worker."""
    if not re.fullmatch(recovery.LEASE, identifier):
        raise ValueError("Choose a session ID from ptm recoveries")
    path = directory(OWNERS) / (identifier + ".room")
    snapshot = recovery.Snapshot.read(path)
    number = snapshot.meta["port"]
    with claim_port(number):
        if recovery.Snapshot.read(path) != snapshot:
            raise RuntimeError("Recovery changed. Check ptm recoveries again.")
        if not snapshot.meta["reports"]:
            raise ValueError("This protected room has no submitted runs")
        if directory_hint:
            game = Bundle.read(directory_hint)
            await snapshot.check_game(game)
        elif "game" in snapshot.meta:
            game = snapshot.description()
        else:
            # Older journals need the exact original build to recover its
            # title, control order and replay support. Never execute it.
            key = snapshot.meta["point"]["build"]
            store = staging.Store(LOCAL, number)
            try:
                if key in store.keys():
                    game = staging.checked(store.root / key, key)
                elif "score" in snapshot.meta["point"]["state"]:
                    game = Bundle.read(ROOT / ".build/startrail")
                else:
                    game = None
                await snapshot.check_game(game)
            except (ValueError, OSError, KeyError, TypeError) as exc:
                raise ValueError(
                    "Supply the original build with --game DIRECTORY for this older room."
                ) from exc
        data = snapshot.extract(game)
        return results.save_verified(data)


async def run(args):
    if args.mode == "vm-games":
        from tools.launcher import vm_demo

        return await vm_demo.run(args)
    if args.mode == "wrap-game":
        return window.wrap(args)
    if args.mode == "new-game":
        return starter.scaffold(args.directory, args.example, args.title)
    if args.mode in ("backup", "verify-backup", "restore"):
        if args.mode == "backup":
            report = backup.create(args.path, results_only=args.results_only)
        elif args.mode == "verify-backup":
            meta = backup.verified(args.path, digest=args.sha256)
            report = backup.summary(meta)
            if args.list:
                report["inventory"] = backup.inventory(args.path, meta)
        else:
            report = backup.restore(
                args.path,
                dry_run=args.dry_run,
                digest=args.sha256,
                results_only=args.results_only,
                run_ids=args.run,
                result_ids=args.result,
                check_ids=args.check,
            )
        print(json.dumps(report, indent=2))
        return
    directory(LOCAL)
    if args.mode == "runtime":
        if args.action == "list":
            print(json.dumps(runtimes.listing(), indent=2))
        elif args.action == "remove":
            name = runtimes.profile(args.profile)
            if runtimes.remove(name):
                print(f"Removed prepared {name} runtime.")
            else:
                print(f"No prepared {name} runtime.")
        else:
            async with Virtax() as machine:
                size = await machine.prepare_runtime(args.profile)
            print(f"Prepared {runtimes.profile(args.profile)} runtime ({size / (1 << 20):.1f} MiB).")
    elif args.mode == "doctor":
        await doctor(args.seats)
    elif args.mode == "recoveries":
        recovery.listing(OWNERS)
    elif args.mode == "recover-results":
        print("Saved results", await recover_results(args.id, args.game))
    elif args.mode == "discard-session":
        await Virtax.reap(discard=args.id)
    elif args.mode == "clean":
        reap_keys(LOCAL)
        staging.reap(LOCAL)
        await Virtax.reap()
        library.reap_incomplete()
    elif args.mode == "close-lobby" and args.offline:
        with claim_port(args.port):
            lobby.LobbyFile(LOCAL, args.port, "", "").remove()
            print("Removed any saved lobby for this studio port.")
    elif args.mode == "staged":
        staging.Store(LOCAL, args.port).listing()
    elif args.mode in ("stage-game", "unstage-game") and args.offline:
        with claim_port(args.port):
            snapshot = recovery.for_port(OWNERS, args.port)
            store = staging.Store(LOCAL, args.port)
            with build_approval(store, args) as approval:
                _, key = store.commit(
                    approval["receipt"],
                    None,
                    protected=snapshot.meta["point"]["build"] if snapshot else None,
                )
                print("Staged" if args.mode == "stage-game" else "Unstaged", key)
    elif args.mode == "saved":
        library.listing()
    elif args.mode == "results":
        results.listing()
    elif args.mode == "history":
        history.listing()
    elif args.mode == "forget-check":
        history.forget(args.id, args.id)
    elif args.mode == "compare-check":
        print(json.dumps(history.comparison(args.id, args.baseline), indent=2))
    elif args.mode == "export-check":
        if args.out.suffix.lower() != ".xml":
            raise ValueError("Choose a new .xml file.")
        raw = ci.junit_bytes(history.read(args.id))
        with args.out.open("xb") as f:
            f.write(raw)
        print(f"Wrote JUnit to {args.out}")
    elif args.mode == "forget-results":
        results.forget(args.id, args.id)
    elif args.mode == "export-results":
        ext = ".zip" if args.test is None else ".json"
        if args.out.suffix != ext:
            raise ValueError(f"Choose a new {ext} file.")
        meta = results.selection(",".join([args.id, *args.include]))
        raw = results.archive(meta) if args.test is None else results.one_fixture(meta, args.test)
        with args.out.open("xb") as f:
            f.write(raw)
        if args.test is not None:
            print(f"Wrote fixture {args.test} to {args.out}")
        else:
            print(f"Wrote {len(results.fixtures(meta))} distinct fixtures to {args.out}")
    elif args.mode == "verify":
        with library.open_saved(args.id) as saved:
            if not await asyncio.to_thread(saved.verify):
                raise ValueError(
                    "This legacy save has no checksums. Reopen it to check its monitor frames."
                )
            detail = (
                "Starting position checksum matches."
                if saved.start_only
                else "Both VM archive checksums match."
            )
            print(f"{args.id}  {detail}")
    elif args.mode == "forget":
        library.forget(args.id)
    elif args.mode in ("run", "play", "preview", "review"):
        if args.viewer_url and not args.viewer_port:
            raise ValueError("Set --viewer-port with --viewer-url")
        if args.viewer_port == args.port:
            raise ValueError("The viewer port must be different from the studio port")
        if not 1 <= args.minutes <= 180:
            raise ValueError("Use a playtest duration of 1 to 180 minutes")
        with claim_port(args.port):
            if args.mode == "review":
                with library.open_saved(args.id) as saved:
                    if saved.start_only:
                        raise ValueError(
                            "This is a saved start. Use ptm use-start ID in a matching GPU studio."
                        )
                    await service(args, saved)
            elif args.mode in ("preview", "run"):
                with window.studio_game(args) as game:
                    args.game = game
                    await service(args)
            else:
                await service(args)
    elif args.mode in ("check", "suite", "certify"):
        if not args.game:
            check_build()
        return await ci.run(args)
    elif args.mode == "prove":
        from tools.prove import prove

        await prove(args)
    else:
        return await remote(args) or 0
    return 0


def main():
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S")
    installed = json.loads(os.environ.get("PTM_INSTALLED_HELP", "{}")) if sys.argv[1:] == ["--help"] else {}
    parser = argparse.ArgumentParser(prog="ptm" if installed else "./ptm", description=__doc__)
    if not installed:
        parser.epilog = "Start with ./ptm play or check the local renderer with ./ptm doctor --local."
    group = parser.add_subparsers(dest="mode", title="commands", metavar="COMMAND", required=True)
    for name, help_text in [
        *installed.items(),
        ("play", "Open a local studio with a fresh Startrail board"),
        ("run", "Start a Virtax GPU studio"),
        ("vm-games", "Open a temporary private VM library on a prepared GPU host"),
        ("preview", "Start a software replay studio"),
        ("wrap-game", "Package a trusted Linux or offline HTML5 game"),
        ("runtime", "Prepare a clean Virtax game runtime for faster launches"),
        ("new-game", "Create a standalone SDK game with source, build instructions and a replay test"),
        ("review", "Reopen a saved start and playable return on this worker"),
        ("saved", "List private saves on disk"),
        ("save-start", "Keep a named GPU starting position without waiting for a player"),
        ("use-start", "Replace the source and OBS picture with a matching saved start"),
        ("backup", "Make a verified private copy of saved games and result sets"),
        ("verify-backup", "Check all files in a private backup without loading a guest"),
        ("restore", "Restore missing saves and results without overwriting existing data"),
        ("results", "List private playtest results without printing notes"),
        ("save-check", "Keep the latest completed studio test report across restarts"),
        ("history", "List saved test reports by date"),
        ("compare-check", "Compare saved reports for the same tests and image requirements"),
        ("export-check", "Write JUnit XML for a saved test report"),
        ("forget-check", "Permanently delete one saved test report by ID"),
        ("auto-results", "Save and clear full batches and save the last reports on room close"),
        ("save-end", "Verify current reports in Results and close the room"),
        ("forget-results", "Permanently delete one saved result set by ID"),
        ("export-results", "Export distinct tests as a ZIP or one JSON fixture without private notes"),
        ("verify", "Check the integrity of a saved start or run without starting a guest"),
        ("forget", "Delete a saved start or run from the private library"),
        ("link", "Print the private creator URL"),
        ("wall", "Print the local read-only URL for OBS"),
        ("share", "Prepare seats and print the player invitation"),
        ("pass", "Create a one-use link. Starts a pass-only room if none is open"),
        ("lobby", "Open the optional stream lobby and print its link"),
        ("lobby-qr", "Show the waiting link in the stream view for two minutes, or hide it"),
        ("list-room", "Show this open room in the stream lobby"),
        ("hide-room", "Remove the current listing while preserving direct play links"),
        ("close-lobby", "Revoke the stream lobby link"),
        ("pause", "Pause new arrivals. Existing viewers can still play"),
        ("resume", "Allow new arrivals again"),
        ("rotate", "Revoke all unclaimed links. Existing viewers keep their places"),
        ("rekey", "Replace OBS or all access links without closing the game"),
        ("status", "Show session state"),
        ("games", "List trusted game builds available between playtests"),
        ("stage-game", "Approve a private copy of a trusted kit build for this studio port"),
        ("staged", "List and verify staged builds on this host"),
        ("unstage-game", "Delete an unused staged copy from this studio port"),
        ("switch-game", "Replace the idle source with a fresh game from ptm games"),
        ("health", "Report studio and worker readiness without credentials or player data"),
        ("check-viewer", "Check the configured viewer site and WebSocket without taking a seat"),
        ("metrics", "Print Prometheus metrics for the local studio"),
        ("stop", "Request shutdown"),
        ("suspend", "Close a protected studio and keep its shared point and submitted runs"),
        ("recoveries", "List protected studio sessions"),
        (
            "recover-results",
            "Copy submitted runs from a stopped recovery to Results without starting a worker",
        ),
        ("discard-session", "Permanently discard a stopped recovery by session ID"),
        ("doctor", "Check the worker installation"),
        ("clean", "Remove orphaned resources from crashed sessions"),
        ("check", "Run an exported JSON regression"),
        ("suite", "Run a directory or ZIP of JSON tests with an optional JUnit report"),
        ("certify", "Test a trusted game through capture, handback and replay"),
        ("prove", "Exercise live GPU capture, branching and regression"),
    ]:
        if installed and name in ("run", "play", "preview", "vm-games"):
            continue
        # The standalone studio archive omits the private library and
        # local VM builds. Only advertise commands available in this tree.
        if name == "vm-games" and not (ROOT / "tools/launcher/vm_demo.py").is_file():
            continue
        sub = group.add_parser(name, help=help_text)
        if name == "vm-games":
            sub.add_argument("--port", type=port, default=7929, help="Loopback port (default 7929)")
            sub.add_argument("--game", choices=("range", "slipstream"), help="Offer just this VM game")
            sub.add_argument("--no-preload", action="store_true", help="Start machines on Play")
            sub.add_argument(
                "--check", action="store_true", help="Check the worker and video encoders and exit"
            )
        if name == "wrap-game":
            window.arguments(sub, user_path)
        if name == "runtime":
            actions = sub.add_subparsers(dest="action", required=True)
            actions.add_parser("list", help="List prepared runtimes and disk use")
            for action, description in (
                ("prepare", "Install and snapshot a runtime before uploading any game"),
                ("remove", "Remove a prepared runtime without changing running guests"),
            ):
                cmd = actions.add_parser(action, help=description)
                cmd.add_argument(
                    "profile", choices=tuple(WINDOW_RUNTIMES), help="Godot 4 Linux shares native"
                )
        if name == "new-game":
            sub.add_argument("directory", type=user_path, help="New project directory")
            sub.add_argument("--example", choices=tuple(starter.EXAMPLES), default="signal-cove")
            sub.add_argument("--title", help="Game title, up to 42 printable characters")
        if name in PORT_MODES or name in ("run", "play", "preview"):
            sub.add_argument("--port", type=port, default=7850)
        if name == "save-check":
            sub.add_argument("id", nargs="?", help="Require this exact run to still be current")
        if name == "lobby-qr":
            sub.add_argument("state", choices=("on", "off"))
        if name == "share":
            sub.add_argument(
                "--lobby",
                action="store_true",
                help="List this new round in the existing lobby after verification and print the lobby URL",
            )
        if name == "lobby":
            sub.add_argument(
                "--keep",
                action="store_true",
                help="Keep the waiting link across studio restarts until revoked",
            )
        if name == "close-lobby":
            sub.add_argument(
                "--offline",
                action="store_true",
                help="Revoke the saved link for this port while the studio is stopped",
            )
        if name == "save-start":
            sub.add_argument("label", help="Private label, up to 64 printable characters")
            sub.add_argument(
                "--shared", action="store_true", help="Save the live room's fixed starting point"
            )
        if name in (
            "review",
            "forget",
            "verify",
            "use-start",
            "discard-session",
            "recover-results",
            "export-results",
            "forget-results",
            "compare-check",
            "export-check",
            "forget-check",
        ):
            sub.add_argument("id")
        if name == "compare-check":
            sub.add_argument("baseline", help="Reference report ID from ptm history")
        if name == "recover-results":
            sub.add_argument(
                "--game", type=user_path, help="Original trusted build for an older kit session"
            )
        if name == "export-check":
            sub.add_argument("out", type=user_path, help="New .xml file")
        if name == "export-results":
            sub.add_argument("out", type=user_path, help="New .zip file or .json with --test")
            sub.add_argument(
                "--test", metavar="N", type=int, help="Export only fixture N (numbered from 1)"
            )
            sub.add_argument(
                "--include",
                metavar="ID",
                action="append",
                default=[],
                help="Add a saved test batch recorded on the same game build. Repeat for more.",
            )
        if name == "auto-results":
            sub.add_argument("setting", choices=("on", "off"))
        if name == "doctor":
            if not installed:
                sub.epilog = "For a local preview, run ./ptm doctor --local from the source checkout."
            sub.add_argument(
                "--seats", type=int, default=3, help="Check resources for this many seats (1-8)"
            )
        if name in ("stage-game", "unstage-game"):
            sub.add_argument(
                "--offline", action="store_true", help="Change builds while this studio is stopped"
            )
        if name == "stage-game":
            sub.add_argument("game", type=user_path, help="Directory of a trusted local SDK build")
        if name in ("switch-game", "unstage-game"):
            sub.add_argument("build", help="Unique build ID prefix of at least 8 hex digits")
        if name == "check-viewer":
            sub.add_argument(
                "--require-stream-view",
                action="store_true",
                help="Require a read-only stream connection with a complete display update sent",
            )
            sub.add_argument(
                "--require-https", action="store_true", help="Reject loopback-only configuration"
            )
            sub.add_argument("--ca-file", type=user_path, help="Trusted CA bundle for a private HTTPS site")
        if name in ("backup", "verify-backup", "restore"):
            sub.add_argument("path", type=user_path, help="Private backup directory")
        if name in ("verify-backup", "restore"):
            sub.add_argument("--sha256", help="Require the metadata_sha256 from a trusted copy")
        if name in ("backup", "restore"):
            sub.add_argument(
                "--results-only",
                action="store_true",
                help="Include saved results and test history only, without VM snapshots",
            )
        if name == "verify-backup":
            sub.add_argument("--list", action="store_true", help="List IDs and dates without player notes")
        if name == "restore":
            for option, label in (
                ("run", "run or named start"),
                ("result", "batch"),
                ("check", "test report"),
            ):
                sub.add_argument(
                    "--" + option,
                    action="append",
                    default=[],
                    metavar="ID",
                    help=f"Select a specific {label}. Repeat to include more items.",
                )
            sub.add_argument(
                "--dry-run", action="store_true", help="Check storage and conflicts without writing"
            )
        if name == "rekey":
            sub.add_argument(
                "scope", choices=("wall", "all"), help="OBS only or creator, OBS and invitations"
            )
        if name == "run":
            sub.add_argument(
                "--recover",
                action="store_true",
                help="Protect and resume the room on this worker and studio port",
            )
        if name == "review":
            sub.set_defaults(
                minutes=45,
                viewer_url=None,
                viewer_port=None,
                game=None,
                seats=3,
                queue=12,
                turn_seconds=480,
                max_per_ip=0,
                ready_seconds=0,
            )
        if name in ("run", "play", "preview"):
            sub.add_argument(
                "--check-config",
                action="store_true",
                help="Check deployment settings and worker without starting a game",
            )
            sub.add_argument(
                "--metrics-key-file", type=user_path, help="Optional read-only Prometheus credential file"
            )
            if name == "play":
                sub.set_defaults(game=ROOT / ".build/startrail")
            else:
                window.studio_arguments(sub, user_path)
            sub.add_argument(
                "--also-game",
                type=user_path,
                action="append",
                default=[],
                help="Additional trusted build to choose between rooms. Repeat for more builds.",
            )
            sub.add_argument(
                "--viewer-port", type=port, help="Separate loopback listener without creator access"
            )
            sub.add_argument(
                "--viewer-url", type=audience_origin, help="HTTPS origin of your viewer-only proxy"
            )
            sub.add_argument("--minutes", type=int, default=45, help="Share link lifetime")
            sub.add_argument("--seats", type=int, default=3, help="Warm game copies (1-8)")
            sub.add_argument("--queue", type=int, default=12, help="Waiting places (0-64)")
            sub.add_argument("--turn-seconds", type=int, default=480, help="Player turn length (60-1800)")
            sub.add_argument(
                "--ready-seconds",
                type=int,
                default=0,
                help="Seconds for a queued viewer to start a turn (10-120, default 0 starts automatically)",
            )
            sub.add_argument(
                "--max-per-ip",
                type=int,
                default=0,
                help="Concurrent players per proxy address (0 disables)",
            )
        if name in ("check", "suite", "certify"):
            sub.add_argument("--preview", action="store_true", help="Use deterministic software replay")
        if name in ("check", "suite"):
            sub.add_argument(
                "file" if name == "check" else "directory",
                type=user_path,
                help="JSON fixture" if name == "check" else "Folder or Virtax Gaming ZIP",
            )
            sub.add_argument(
                "--rule",
                choices=["original", "patched", "compare"],
                help="Neon Quay rule (default compare)",
            )
            sub.add_argument("--game", type=user_path, help="Trusted SDK build for a moment.replay/v1 test")
            sub.add_argument(
                "--strict-pixels",
                action="store_true",
                help="Require exact start and return monitor hashes for SDK tests",
            )
            sub.add_argument("--junit", type=user_path, help="Write an XML report for CI")
        if name == "certify":
            sub.add_argument("game", type=user_path, help="Trusted SDK game directory")
            sub.add_argument("--setup", help="Creator buttons, taps or drags before sharing")
            sub.add_argument(
                "--moves", help="Player route to hand back, e.g. 2,3,4,3 or 120x80,2,20x50-100x90"
            )
            sub.add_argument(
                "--screens", type=user_path, help="Save full-resolution PNGs in a new directory"
            )
            sub.add_argument(
                "--require-change",
                action="store_true",
                help="Fail if no probe or player move changes the settled picture",
            )
            sub.add_argument("--out", type=user_path, help="New .json file for a portable replay test")
        if name == "prove":
            sub.add_argument("--out", type=user_path, default=ROOT / ".build/proof")
    try:
        return asyncio.run(run(parser.parse_args()))
    except (OSError, RuntimeError, ValueError, Refused, aiohttp.ClientError, TimeoutError) as e:
        print(f"ptm: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
