"""Owner-only game library with optional, on-demand Virtax standby."""

import asyncio
import contextlib
import fcntl
import json
import mimetypes
import os
import re
import secrets
import socket
from dataclasses import dataclass, field

from aiohttp import ClientError, ClientSession, UnixConnector, WSMsgType, web

from tools.launcher.audio import Audio
from tools.launcher.community import configured as shared_shaders
from tools.launcher.keyboard import LAYOUTS, Keyboard, catalog
from tools.launcher.library import (
    ART,
    CONFIG,
    DATA,
    PLAY,
    ROOT,
    RUNTIME,
    STATE,
    UNIT,
    Library,
    executable,
    read,
)
from tools.launcher.local_files import directory, open_regular
from tools.launcher.quality import AV1_DEEP, AVC_HIGH, FAST_DESKTOP, RATES, STREAMS, options
from tools.launcher.requirements import prerequisites
from tools.launcher.standby import Standby

WEB = ROOT / "examples/launcher"
STATIC = {
    "index.html",
    "launcher.css",
    "launcher.js",
    "preferences.js",
    "navigation.js",
    "player.js",
    "flight.js",
    "controls.js",
    "audio.js",
    "metrics.js",
    "keyboard.js",
    "virtax.svg",
    "range.svg",
    "slipstream.png",
}
MODES = {h: f"{h * 16 // 9}x{h}" for h in RATES}
SID = re.compile("[0-9a-f]{16}")


@dataclass
class Viewer:
    socket: web.WebSocketResponse
    sid: str | None = None
    lease: str = field(default_factory=lambda: secrets.token_hex(8))
    released: asyncio.Event = field(default_factory=asyncio.Event)


def error(message, status=400):
    return web.json_response({"error": message}, status=status)


async def run(*args):
    child = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
    )
    return await child.wait()


class Sessions:
    def __init__(self):
        self.lock = asyncio.Lock()

    def current(self):
        return read(PLAY / "current.json")

    async def start(self, key, height, fps, on_stop=""):
        if self.current():
            raise ValueError("End the current session before switching games.")
        sid = secrets.token_hex(8)
        result = await run(
            "systemd-run",
            "--user",
            "--collect",
            "--quiet",
            f"--unit={UNIT}",
            "--property=Type=exec",
            "--property=UMask=0077",
            "--property=RuntimeDirectory=virtax-play",
            "--property=RuntimeDirectoryMode=0700",
            "--property=TimeoutStopSec=8",
            "--property=TasksMax=8192",
            *([f"--property=ExecStop={on_stop}"] if on_stop else []),
            f"--working-directory={ROOT}",
            str(ROOT / "tools/launcher/desktop.sh"),
            sid,
            key,
            MODES[height],
            str(fps),
        )
        if result:
            raise ValueError("Could not reserve a game desktop. Check for another active session.")
        for _ in range(150):
            await asyncio.sleep(0.1)
            session = self.current()
            if session and session["sid"] == sid:
                return session
            if not PLAY.exists():
                break
        # If startup stalled, release only the unit that this call just started.
        if not self.current() and PLAY.exists():
            await run("systemctl", "--user", "stop", UNIT)
        raise ValueError("The desktop couldn't start. Check the game installation and display.")

    async def control(self, sid, command):
        session = self.current()
        if not session or session["sid"] != sid:
            raise ValueError("That session has ended. Refresh your library.")
        if command == "stop":
            if await run("systemctl", "--user", "stop", UNIT):
                raise ValueError("Couldn't end the session. Try again.")
        elif command == "action" and session["action"]:
            try:
                async with ClientSession(connector=connector(sid)) as client:
                    async with client.post("http://localhost/action") as response:
                        if response.status != 200:
                            raise ValueError("This game is already starting or running.")
            except ClientError as exc:
                raise ValueError("The game desktop is no longer available.") from exc
        else:
            raise ValueError("Unknown session action.")


def connector(sid):
    if not SID.fullmatch(sid):
        raise ValueError("Invalid session ID")
    return UnixConnector(path=str(PLAY / f"{sid}.sock"))


async def forward(source, target, audio, *, video=False, keyboard=None):
    async for msg in source:
        if video and msg.type == WSMsgType.BINARY:
            if (packet := audio.frame(msg.data)) is not None:
                await target.send_bytes(packet)
                if packet == b"\x0c":
                    # Give the delivery marker its own TCP write on the
                    # browser-facing hop. The tiny delay is included in
                    # the estimate, biasing it conservatively.
                    await asyncio.sleep(0.001)
        elif not video and msg.type == WSMsgType.TEXT:
            # Measure the actual player's round trip, including any video
            # queued on this connection. Never forward probes to a game.
            if msg.data == '["ping"]':
                await source.send_bytes(b"\x06")
                continue
            if msg.data.startswith('["audio",'):
                match msg.json():
                    case ["audio", str(mode)]:
                        audio.select(mode)
                continue
            if keyboard and '"layout"' in msg.data:
                match msg.json():
                    case ["layout", str(key)] if key in LAYOUTS:
                        # Serialize layout changes with input so the next key can't overtake one.
                        if key != keyboard.layout:
                            await target.send_json(["release"])
                            await keyboard.apply(key)
                        if key != keyboard.layout:
                            # The browser may already have requested a different layout.
                            failed = json.dumps([key, keyboard.layout or "us"]).encode()
                            await source.send_bytes(b"\x04" + failed)
                continue
            await target.send_str(msg.data)
        else:
            break


async def bridge(ws, sid, settings, *, vm_socket=None):
    # The child owns Xlib. A lost X server can never take down the library.
    try:
        target = UnixConnector(path=str(vm_socket)) if vm_socket else connector(sid)
        async with ClientSession(connector=target) as client:
            url = "http://localhost/stream"
            keyboard = None
            if vm_socket:
                # The guest owns its X server and consumes physical game controls.
                url += "/" + sid
            else:
                # Controls resolves DOM positions against US keysyms on connection.
                keyboard = Keyboard(PLAY, sid)
                await keyboard.apply("us")
            async with client.ws_connect(url, params=settings, max_msg_size=16 << 20) as stream:
                audio = Audio()
                tasks = [
                    asyncio.create_task(forward(ws, stream, audio, keyboard=keyboard)),
                    asyncio.create_task(forward(stream, ws, audio, video=True)),
                ]
                try:
                    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                if stream.close_code == 1013:
                    await ws.close(code=1013, message=b"Playback stalled")
                elif stream.close_code == 4004:
                    await ws.close(code=4004, message=b"Session ended")
    except (ClientError, ConnectionError):
        await ws.close(code=1013, message=b"Reconnecting to desktop")


def trusted_owner(request, owner):
    sock = request.transport.get_extra_info("socket")
    if not sock or sock.family != socket.AF_UNIX:
        return False
    # Only Tailscale Serve, via the owner's private Unix socket, may assert identity.
    if (
        not owner
        or request.host.lower() != "localhost"
        or request.headers.getall("X-Forwarded-Host", []) != [owner["host"]]
        or request.headers.getall("X-Forwarded-Proto", []) != ["https"]
        or request.headers.getall("Tailscale-User-Login", []) != [owner["login"]]
    ):
        raise web.HTTPForbidden()
    return True


def application(port, token, owner=None, *, library=None, sessions=None, standby=(), authorize=None):
    library = library or Library()
    host_desktop = sessions is None
    sessions = sessions or Sessions()
    machines = {item.game: item for item in standby}
    viewer = None
    sockets = set()
    # Remember only the latest attachment per VM and one for the desktop.
    # A paused session can have newer progress even when nobody is watching.
    last_viewers = {}

    def observe(active, game=None):
        if active and (last := last_viewers.get(game)) and last[0] == active["sid"]:
            return {**active, "lastViewer": last[1]}
        return active

    def attach(candidate, active):
        candidate.sid = active["sid"]
        game = active["app"] if active.get("virtual") else None
        last_viewers[game] = candidate.sid, candidate.lease

    async def check_stop(active, data):
        # Both checks run under sessions.lock, before the session is ended.
        guarded = "lastViewer" in data
        if guarded and data["lastViewer"] != active.get("lastViewer"):
            raise ValueError("This session was resumed. Check its progress before ending it.")
        idle = data.get("ifIdle") is True
        if not (guarded or idle) or not viewer or viewer.sid != active["sid"] or viewer.socket.closed:
            return
        # In the player, the close and Stop can arrive in either order.
        # Never force a viewer off its stream.
        if not idle:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(viewer.released.wait(), timeout=1)
        if viewer and not viewer.socket.closed:
            raise ValueError("This game is now playing on another screen. Check the library.")

    @web.middleware
    async def protect(request, handler):
        remote = trusted_owner(request, owner)
        host = owner["host"] if remote else request.host.lower()
        if not remote and host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            raise web.HTTPForbidden()
        expected = f"{'https' if remote else 'http'}://{host}"
        origin = request.headers.getall("Origin", [])
        if origin or request.method != "GET" or request.path.startswith("/stream/"):
            if origin != [expected]:
                raise web.HTTPForbidden()
        if not remote and request.path.startswith(("/api/", "/art/")):
            auth = request.headers.get("Authorization", "")
            if not secrets.compare_digest(auth.encode(), f"Bearer {token}".encode()):
                raise web.HTTPUnauthorized()
        try:
            return await handler(request)
        except json.JSONDecodeError:
            return error("Invalid JSON data.")
        except ValueError as exc:
            return error(str(exc), 409)

    async def headers(request, response):
        response.headers.update(
            {
                "Content-Security-Policy": "default-src 'self'; img-src 'self' blob:; "
                "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Cache-Control": "private, no-store",
            }
        )

    async def static(request):
        filename = request.match_info.get("file", "index.html")
        if filename in {"manrope-latin-wght-normal.woff2", "space-grotesk-latin-wght-normal.woff2"}:
            return web.FileResponse(ROOT / "web/fonts" / filename)
        if filename not in STATIC:
            raise web.HTTPNotFound()
        response = web.FileResponse(WEB / filename)
        # Compress only whole, public launcher assets. Keep owner data and
        # already compressed fonts and images out of this path.
        if filename.endswith((".js", ".css", ".html", ".svg")):
            response.headers["Vary"] = "Accept-Encoding"
            encodings = (v.strip().lower() for v in request.headers.get("Accept-Encoding", "").split(","))
            if request.method == "GET" and "Range" not in request.headers and "gzip" in encodings:
                response.enable_compression(force=web.ContentCoding.gzip)
        return response

    def open_art(filename):
        if not ART.fullmatch(filename):
            raise FileNotFoundError
        _, apps, _ = library.load()
        if not any(filename in (a.hero, a.cover, a.icon) for a in apps.values()):
            raise FileNotFoundError
        with directory(DATA / "art") as root:
            return open_regular(root, filename)

    async def art(request):
        filename = request.match_info["file"]
        try:
            image = await asyncio.to_thread(open_art, filename)
        except OSError:
            raise web.HTTPNotFound() from None
        # Stream the exact file we checked. FileResponse can reopen a path
        # or substitute a compressed sibling that the host never selected.
        return web.Response(body=image, content_type=mimetypes.guess_type(filename)[0])

    def snapshot():
        state = {"session": observe(sessions.current())}
        if (
            state["session"]
            and viewer is not None
            and not viewer.socket.closed
            and viewer.sid == state["session"]["sid"]
        ):
            # An attached desktop can be released only from its current screen.
            state["desktopInUse"] = True
        # The desktop remains a single session. Each virtual title can
        # retain its own paused copy while another title is being played.
        # Preserve the primary session field for existing viewers.
        chosen, latest = None, None
        for key, machine in machines.items():
            vm = machine.state()
            entry = state.setdefault("standby", {})[key] = {
                "height": machine.spec.height,
                **{k: vm[k] for k in ("phase", "ticket", "expires", "keep") if k in vm},
            }
            if getattr(machine, "saves", None):
                entry["progress"] = machine.progress(vm)
            if vm["session"]:
                entry["session"] = observe(vm["session"], key)
                if (
                    vm["phase"] == "playing"
                    and viewer is not None
                    and not viewer.socket.closed
                    and viewer.sid == vm["session"]["sid"]
                ):
                    # Changes on every attachment, even when the same game
                    # reconnects. A stale confirmation cannot evict it.
                    entry["viewer"] = viewer.lease
                rank = vm["phase"] == "playing", vm.get("used", 0)
                if latest is None or rank > latest:
                    latest, chosen = rank, entry["session"]
        state["session"] = state["session"] or chosen
        return state

    def by_id(state, sid):
        current = state["session"]
        if current and current["sid"] == sid:
            return current
        for entry in state.get("standby", {}).values():
            if (session := entry.get("session")) and session["sid"] == sid:
                return session
        return None

    def occupied(state):
        active = state["session"]
        return bool(active and not active.get("virtual")) or any(
            m["phase"] == "playing" for m in state.get("standby", {}).values()
        )

    async def info(request):
        rates = STREAMS if "slipstream" in machines else RATES
        catalog = library.describe()
        desktops = any(not app.get("vmOnly") for app in catalog["apps"])
        if desktops:
            catalog["fastDesktop"] = FAST_DESKTOP
        host = host_desktop and desktops
        issues = prerequisites(host, machines)
        return web.json_response(
            {**catalog, **snapshot(), "rates": rates, "fastPlay": bool(machines), "setup": issues}
        )

    async def status(request):
        # During Play, return a progress change as soon as the local worker
        # publishes it. A regular library refresh never waits or takes the
        # launch lock. Keep the reservation ticket out of the request URL.
        vm = machines.get(request.query.get("watch"))
        phase = request.query.get("phase")
        if vm and phase in ("booting", "shaders", "loading", "resetting"):
            initial = vm.state()
            if initial["phase"] == phase:
                for _ in range(120):
                    await asyncio.sleep(0.025)
                    if not request.transport or request.transport.is_closing():
                        break
                    current = vm.state()
                    if current["phase"] != phase or current["ticket"] != initial["ticket"]:
                        break
        return web.json_response(snapshot())

    async def keyboards(request):
        return web.json_response(await asyncio.to_thread(catalog))

    def valid_ticket(key, height, ticket):
        return (
            key in machines
            and height == machines[key].spec.height
            and isinstance(ticket, str)
            and SID.fullmatch(ticket)
        )

    async def wait_for_pause(sid, *, reserved=None):
        # The old socket close and the next request travel on different
        # connections. Either may arrive first. Wait here so the player
        # doesn't spend another round trip polling the old machine.
        if not isinstance(sid, str) or not SID.fullmatch(sid):
            return False
        old = by_id(snapshot(), sid)
        if not old or not old.get("virtual") or old["app"] not in machines:
            return False
        machine = machines[old["app"]]
        async with asyncio.timeout(3):
            while True:
                state = machine.state()
                if not state["session"] or state["session"]["sid"] != sid:
                    return False
                if state["phase"] == "paused" and viewer is reserved:
                    return True
                await asyncio.sleep(0.005)

    def check_access(request):
        # A queued or multi-step command can outlast the device used to send it.
        if authorize and not authorize(request):
            raise ValueError("The device no longer has access.")

    async def claim(request, machine, ticket, fps, command):
        if "loadFlight" in command:
            revision = command["loadFlight"]
            if (
                not getattr(machine, "saves", None)
                or not isinstance(revision, str)
                or not SID.fullmatch(revision)
            ):
                raise ValueError("Invalid saved flight")
            await machine.claim(ticket, fps, load=revision)
        else:
            await machine.claim(ticket, fps)
        # The guest is still paused. Check again before updating Recent
        # or attaching this screen, including after a slow saved-game load.
        check_access(request)

    async def connect_vm(request, command, candidate):
        """Consume a reservation or resume an existing VM, never start a desktop."""
        nonlocal viewer
        if (
            not isinstance(command, dict)
            or not isinstance(command.get("quality"), str)
            or command.get("codec") not in ("av1", AV1_DEEP, "h264", AVC_HIGH)
            or type(command.get("fps")) is not int
            or ("sid" in command and ("id" in command or "ticket" in command or "loadFlight" in command))
        ):
            raise ValueError("Invalid VM request")
        async with sessions.lock:
            check_access(request)
            state = snapshot()
            if state["session"] and not state["session"].get("virtual"):
                raise ValueError("Desktop already in use")
            if "lastViewer" in command:
                # Guard an automatic resume even if another screen both
                # attached and paused since the last status request. Check
                # before any transfer, claim or change to the viewer slot.
                active = by_id(state, command.get("sid"))
                if (
                    not active
                    or not isinstance(command["lastViewer"], str)
                    or command["lastViewer"] != active.get("lastViewer")
                    or "moveFrom" in command
                    or "switchFrom" in command
                ):
                    raise ValueError("Previous screen changed")
            if "moveFrom" in command:
                active = by_id(state, command.get("sid"))
                entry = state["standby"].get(active["app"]) if active else None
                if (
                    not entry
                    or not entry.get("viewer")
                    or command["moveFrom"] != entry["viewer"]
                    or "switchFrom" in command
                    or command["fps"] not in STREAMS[entry["height"]]
                    or command["quality"] not in STREAMS[entry["height"]][command["fps"]]
                ):
                    raise ValueError("Previous screen changed")
                # Reserve the single player slot before awaiting the close.
                # No new input is accepted until the old VM has released
                # every held control and acknowledged pause.
                previous, viewer = viewer, candidate
                async with asyncio.timeout(3):
                    await previous.socket.close(code=4010, message=b"Game moved")
                if not await wait_for_pause(active["sid"], reserved=candidate):
                    raise ValueError("Previous session ended")
                check_access(request)
                state = snapshot()
            elif viewer is not None:
                return None
            else:
                viewer = candidate
            if "switchFrom" in command:
                old = by_id(state, command["switchFrom"])
                if not old or occupied(state) or old["sid"] == command.get("sid"):
                    raise ValueError("Previous session changed")
            match command:
                case {"id": str(key), "ticket": str(ticket), "height": int(h), "fps": int(fps)} if (
                    valid_ticket(key, h, ticket) and fps in STREAMS[h]
                ):
                    if state["standby"][key].get("session") or key not in library.load()[1]:
                        raise ValueError("Game unavailable")
                    await claim(request, machines[key], ticket, fps, command)
                    library.edit({"played": key})
                    state = snapshot()
                    active = state["standby"][key].get("session")
                case {"sid": str(sid)}:
                    active = by_id(state, sid)
                case _:
                    raise ValueError("Reservation changed")
            if not active or not active.get("virtual") or active["app"] not in machines:
                raise ValueError("VM unavailable")
            attach(candidate, active)
            state["session"] = state["standby"][active["app"]]["session"] = observe(active, active["app"])
            query = {
                "codec": command.get("codec"),
                "fps": str(command.get("fps")),
                "quality": command.get("quality"),
            }
            return state, options(query, active["height"], active["fps"], virtual=True)

    async def play_vm(candidate, active, settings):
        await bridge(candidate.socket, active["sid"], settings, vm_socket=machines[active["app"]].socket)

    async def change(request):
        nonlocal viewer
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType()
        data = await request.json()
        if request.match_info["method"] == "discover" and data == {}:
            return web.json_response(await asyncio.to_thread(library.preview))

        guarded = {"check_access": lambda: check_access(request)} if authorize else {}
        async with sessions.lock:
            check_access(request)
            match request.match_info["method"], data:
                case "standby", {"id": str(key), "enabled": bool(enabled)} if key in machines:
                    _, apps, _ = library.load()
                    target = machines[key]
                    if enabled:
                        if key not in apps or occupied(snapshot()):
                            raise ValueError("Return to the library before preparing another VM.")
                        if (
                            not isinstance(data.get("quality", ""), str)
                            or type(data.get("keep", True)) is not bool
                        ):
                            return error("Invalid VM settings.")
                        await target.enable(
                            fps=data.get("fps", 60),
                            codec=data.get("codec", "av1"),
                            quality=data.get("quality", "balanced"),
                            keep=data.get("keep", True),
                            **guarded,
                        )
                    else:
                        ticket = data.get("ticket")
                        if not isinstance(ticket, str) or not SID.fullmatch(ticket):
                            return error("Missing VM reservation.")
                        await target.disable(ticket)
                case "start", {"id": str(key), "height": int(h), "fps": int(fps)} if fps in STREAMS.get(
                    h, {}
                ):
                    _, apps, _ = library.load()
                    if key not in apps:
                        return error("This app is unavailable on the host.", 404)
                    state = snapshot()
                    if viewer is not None or occupied(state):
                        raise ValueError("The current game is still in use.")
                    if state.get("standby", {}).get(key, {}).get("session"):
                        raise ValueError("Resume the paused game or end its session first.")
                    if "ticket" in data:
                        ticket = data["ticket"]
                        if not valid_ticket(key, h, ticket):
                            return error("Invalid Virtax VM launch.")
                        await claim(request, machines[key], ticket, fps, data)
                    else:
                        if "loadFlight" in data or not apps[key].command or h not in RATES:
                            return error("This game or display requires a Virtax VM.")
                        if not executable(apps[key].command[0]):
                            return error("This app is unavailable on the host.", 404)
                        await sessions.start(key, h, fps, apps[key].on_stop)
                    library.edit({"played": key})
                case "save", {"sid": str(sid), "park": str(park), "revision": str(revision), **options}:
                    if options and (len(options) != 1 or options.get("release") is not True):
                        return error("Invalid save options.")
                    active = by_id(snapshot(), sid)
                    if (
                        not active
                        or active["app"] != "slipstream"
                        or not active.get("virtual")
                        or not SID.fullmatch(park)
                        or (revision and not SID.fullmatch(revision))
                        or (viewer and viewer.sid == sid)
                    ):
                        raise ValueError("Pause the current flight before saving.")
                    await machines["slipstream"].save(sid, park, revision, **options, **guarded)
                case ("stop" | "action") as method, {"sid": str(sid)}:
                    active = by_id(snapshot(), sid)
                    if method == "stop" and active:
                        await check_stop(active, data)
                        check_access(request)
                    if active and active.get("virtual") and active["app"] in machines:
                        if method != "stop":
                            raise ValueError("That VM session has ended. Refresh your library.")
                        if type(data.get("release", False)) is not bool:
                            return error("Invalid VM option.")
                        await machines[active["app"]].end(sid, release=data.get("release", False))
                    else:
                        if active is None:
                            raise ValueError("That session has ended. Refresh your library.")
                        await sessions.control(sid, method)
                    # End invalidates the session before its encoder has
                    # necessarily drained. Retire only that viewer now.
                    # The old bridge's finally block checks identity so it
                    # cannot release a new player when cleanup finishes.
                    if method == "stop" and viewer is not None and viewer.sid == sid:
                        viewer = None
                case "shelf", dict() if "played" not in data:
                    if "import" in data:
                        await asyncio.to_thread(library.edit, data)
                    else:
                        library.edit(data)
                case _:
                    return error("Unknown action or unsupported stream settings.")
            return await info(request)

    async def play(request):
        nonlocal viewer
        remote = trusted_owner(request, owner)
        ws = web.WebSocketResponse(max_msg_size=512, heartbeat=10, compress=False)
        await ws.prepare(request)
        candidate = Viewer(ws)
        sockets.add(ws)
        try:
            first = await ws.receive(timeout=5)
            if first.type != WSMsgType.TEXT or (
                not remote and not secrets.compare_digest(first.data.encode(), token.encode())
            ):
                await ws.close(code=1008)
                return ws
            sid = request.match_info["sid"]
            if sid == "ready" and machines:
                # A visible library may complete the WebSocket handshake
                # while its VM gets ready. No play slot is held, no guest
                # runs and no pixels flow until an explicit owner action.
                message = await ws.receive(timeout=300)
                if message.type != WSMsgType.TEXT:
                    return ws
                try:
                    command = message.json()
                    if isinstance(command, dict) and "switchFrom" in command:
                        if not await wait_for_pause(command["switchFrom"]):
                            raise ValueError("Previous session ended")
                except (ValueError, TimeoutError):
                    await ws.close(code=4004, message=b"VM unavailable")
                    return ws
                try:
                    result = await connect_vm(request, command, candidate)
                except (ValueError, TimeoutError):
                    await ws.close(code=4004, message=b"VM unavailable")
                    return ws
                if not result:
                    await ws.close(code=4009, message=b"Another tab is playing")
                    return ws
                state, settings = result
                await ws.send_json(state)
                await play_vm(candidate, state["session"], settings)
                return ws
            # Claim the slot under the same lock as Stop and connect_vm.
            # Never attach between the idle check and the end of a session.
            async with sessions.lock:
                if authorize and not authorize(request):
                    await ws.close(code=4004, message=b"VM unavailable")
                    return ws
                state = snapshot()
                active = by_id(state, sid)
                if active and active.get("virtual") and not state["session"].get("virtual"):
                    active = None
                if active and viewer is None:
                    attach(candidate, active)
                    viewer = candidate
            if not active:
                await ws.close(code=4004, message=b"Session ended")
            elif viewer is not candidate:
                await ws.close(code=4009, message=b"Another tab is playing")
            else:
                settings = options(
                    request.query,
                    active["height"],
                    active["fps"],
                    virtual=active.get("virtual"),
                    fast_desktop=active.get("fastDesktop") is True,
                )
                if active.get("virtual") and active["app"] in machines:
                    await play_vm(candidate, active, settings)
                else:
                    await bridge(ws, sid, settings)
        except (TimeoutError, ConnectionError):
            await ws.close()
        finally:
            sockets.discard(ws)
            if viewer is candidate:
                viewer = None
            candidate.released.set()
        return ws

    async def close(server):
        # Idle tabs also hold a stream while a VM is ready. Close those
        # handshakes alongside the player so a restart or Ctrl+C doesn't
        # wait for every handler's receive timeout. Bound unresponsive peers.
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(1):
                await asyncio.gather(
                    *(ws.close(code=1012, message=b"Library restarting") for ws in sockets),
                    return_exceptions=True,
                )

    app = web.Application(middlewares=[protect], client_max_size=4096)
    app.on_response_prepare.append(headers)
    app.on_shutdown.append(close)
    app.router.add_get("/", static)
    app.router.add_get("/api/library", info)
    app.router.add_get("/api/status", status)
    app.router.add_get("/api/keyboards", keyboards)
    app.router.add_post("/api/{method}", change)
    app.router.add_get("/stream/{sid}", play)
    app.router.add_get("/art/{file}", art)
    app.router.add_get("/{file}", static)
    return app


def main(port=7928):
    os.umask(0o077)
    STATE.mkdir(mode=0o700, exist_ok=True, parents=True)
    # Refuse a second instance before it can unlink the live Serve socket.
    with (STATE / "library.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SystemExit("The game library is already running.") from exc
        serve(port)


def configured_games(settings, apps, *, config=CONFIG / "library.json"):
    standby = []
    if settings.get("virtax_range") is True and "range" in apps:
        standby.append(Standby())
    if "slipstream" in apps and not apps["slipstream"].command:
        shared_shaders(settings)
        standby.append(Standby(game="slipstream"))
    for key, app in apps.items():
        if app.portable:
            standby.append(Standby(game=key, config=config))
    return standby


def serve(port):
    try:
        settings, apps, _ = Library().load()
    except ValueError as exc:
        raise SystemExit(f"Cannot open the game library. {exc}") from None
    standby = configured_games(settings, apps)
    owner = read(CONFIG / "owner.json")
    if owner and not (owner.get("host") and owner.get("login")):
        raise ValueError("Missing Tailscale host or owner")
    link = STATE / "link"
    if not link.exists():
        link.write_text(f"http://localhost:{port}/#{secrets.token_urlsafe(32)}\n")
    token = link.read_text().strip().partition("#")[2]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{43}", token):
        raise ValueError("Malformed private launcher link")
    sock = None
    if owner:
        directory = RUNTIME / "virtax-gaming"
        directory.mkdir(mode=0o700, exist_ok=True)
        sock = directory / "serve.sock"
        with contextlib.suppress(FileNotFoundError):
            sock.unlink()
    web.run_app(
        application(port, token, owner, standby=standby),
        host="127.0.0.1",
        port=port,
        path=sock,
        access_log=None,
        shutdown_timeout=3,
    )
