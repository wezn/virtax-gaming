"""The desktop app: connect, sign in, choose a game, play and come back to it."""

import asyncio
import ctypes as ct
import io
import time
from contextlib import suppress

import aiohttp
from PIL import Image

from ..access import PREPARING, Access, Gateway, Refused, SignedOut, catalog
from ..formats import NAMES, Formats
from ..media import BACKENDS, MediaError
from ..playback import play
from ..protocol import RATES, ProtocolError
from . import pairing, ui
from .ui import CANCEL, DIM, EDGE, INK, MINT, PANEL, RAISED, WARN, Art, Item, View

QUALITY = {"economy": "Saves data", "balanced": "Balanced", "quality": "Best picture"}
CODEC = {"auto": "Automatic", "av1-10": "AV1 10-bit", "av1": "AV1", "h264": "H.264"}
STAGES = {
    "booting": "Starting your virtual PC",
    "shaders": "Preparing graphics",
    "loading": "Loading your game",
    "resetting": "Preparing a fresh game",
}
REFRESH = 4
KEYS = "1234567890", "qwertyuiop", "asdfghjkl-", "zxcvbnm.:/"
DONE = object()


class Closed(Exception):
    """The player closed the window."""


def explain(exc):
    """A title and a next step for any failure, without addresses or server text."""
    if isinstance(exc, Refused):
        return "That didn't work", str(exc)
    if isinstance(exc, aiohttp.ClientConnectorCertificateError | aiohttp.ServerFingerprintMismatch):
        return (
            "This library isn't trusted",
            "Its security certificate could not be verified, so nothing was sent. Check the address, "
            "and this computer's date and time. Then ask the person who runs the library.",
        )
    if isinstance(exc, MediaError):
        return (
            "Can't show this game",
            f"{exc}. Update your graphics driver, or choose another video format or the CPU decoder "
            "in Settings.",
        )
    if isinstance(exc, ProtocolError):
        return (
            "Unexpected reply from the library",
            "The app and the library may be different versions. Update the app, or play in your browser.",
        )
    return (
        "Can't reach the library",
        "Check your internet connection and any VPN. The library may also be off or restarting.",
    )


class App:
    def __init__(self, player, settings, directory, grants, *, formats=None, ca=None, browse=None):
        self.player, self.settings, self.directory, self.grants = player, settings, directory, grants
        self.every = formats or Formats.probe()
        self.ca = ca  # Only tests and demonstrations pass their own.
        self.browse = browse or (lambda url: player.lib.vx_browse(url.encode()))
        self.ui = ui.UI(player)
        self.art = {}
        self.api = None
        self.state = {}
        self.values = (ct.c_int * 6)()
        self.toast = ""
        for name in ("volume", "output", "decoder"):
            self.apply(name)

    # Window -------------------------------------------------------------------

    async def choose(self, build, *, until=None, spin=None, changed=None):
        """Show a page until the player chooses.

        until is a task or a function that ends the page early, which returns DONE.

        changed() is checked while idle. The page is built again when its value changes.
        """
        poll, handle = self.player.lib.vx_poll, self.player.handle
        seen = changed() if changed else None
        self.ui.show(build)
        while True:
            result, stale = None, False
            for _ in range(128):
                if not (kind := poll(handle, self.values)):
                    break
                if kind == 6:
                    raise Closed
                if kind in (8, 12):
                    stale = True
                elif kind == 11:
                    self.player.lib.vx_lose(handle)
                    stale = True
                elif kind == 10:
                    self.player.sound()
                elif kind == 1 and self.values[1] and self.values[0] == 68:  # F11
                    self.fullscreen()
                    stale = True
                elif kind in (1, 2, 3, 4, 9):
                    result = self.ui.event(kind, self.values)
                    if result is not None:
                        break
            if result is None and self.player.lib.vx_focused(handle):
                result = self.ui.tick()
            if result is CANCEL:
                result = self.ui.view.cancel
            if callable(result):
                # A setting changed in place.
                result = result()
                stale = True
            if result is not None:
                return result
            if until and (until() if callable(until) else until.done()):
                return DONE
            if changed and (now := changed()) != seen:
                seen, stale = now, True
            if stale:
                self.ui.show(build)
            if spin and (place := spin()):
                self.ui.spin(time.monotonic(), *place)
            await asyncio.sleep(0.008)

    def center(self, dy=0):
        return self.ui.canvas.width / 2, self.ui.canvas.height / 2 + dy

    def fullscreen(self):
        self.player.lib.vx_fullscreen(self.player.handle)

    def save(self):
        with suppress(OSError):
            self.settings.save(self.directory)

    async def dialog(self, title, text, *buttons, until=None, clear=False):
        """Ask one question. Cancel is always the last button and has the first focus."""
        cancel = buttons[-1][0]

        def build(w, h):
            width, x = 620, (w - 620) / 2
            wrapped = text
            lines = max(1, sum(len(p) // 60 + 1 for p in wrapped.split("\n")))
            height = 176 + lines * 26
            y = (h - height) / 2
            each = (width - 64 - 14 * (len(buttons) - 1)) / len(buttons)
            items = [
                Item(
                    result,
                    label,
                    (x + 32 + i * (each + 14), y + height - 78, each, 50),
                    "button" if result == cancel and len(buttons) > 1 else "primary",
                )
                for i, (result, label) in enumerate(buttons)
            ]

            def paint(c):
                c.fill((x, y, width, height), PANEL, 20, edge=EDGE)
                c.text(x + 32, y + 46, title, 24, INK, 700, title=True, width=width - 64)
                c.paragraph(x + 32, y + 86, text, width - 64)

            return View(
                "dialog:" + title, items, paint, cancel=cancel, focus=cancel, dialog=True, clear=clear
            )

        return await self.choose(build, until=until)

    def header(self, c, title, text=""):
        c.logo(56, 38, 34)
        c.text(102, 55, "VIRTAX", 17, INK, 700, title=True)
        c.text(56, 128, title, 34, INK, 700, title=True, width=c.width - 420)
        if text:
            c.text(56, 168, text, 16, DIM, width=c.width - 112)

    # First run and sign-in ------------------------------------------------------

    async def run(self):
        """Every path ends here. A failure always leads to a page with a next step."""
        try:
            while True:
                if not self.settings.origin:
                    await self.setup()
                    continue
                try:
                    await self.session()
                except (Refused, MediaError, ProtocolError, aiohttp.ClientError, OSError) as exc:
                    title, text = explain(exc)
                    choice = await self.recovery(title, text)
                    if choice == "forget":
                        await self.change_library()
        except Closed:
            pass

    async def recovery(self, title, text):
        def build(w, h):
            items = [
                Item("retry", "Try again", (56, 330, 200, 54), "primary"),
                Item("browser", "Open in browser", (272, 330, 230, 54)),
                Item("settings", "Settings", (518, 330, 160, 54)),
                Item("forget", "Use another library", (694, 330, 250, 54), "quiet"),
            ]

            def paint(c):
                self.header(c, title)
                c.paragraph(56, 186, text, 760, 18)

            return View("recovery", items, paint, cancel="retry")

        while True:
            choice = await self.choose(build)
            if choice == "browser":
                self.browse(self.settings.origin)
            elif choice == "settings":
                await self.options()
            else:
                return choice

    async def setup(self, address=""):
        """Ask for the library's address. A pasted invite link works too."""
        entry = {"text": address, "error": ""}

        def write(text):
            entry.update(text=text[:600], error="")
            return entry["text"]

        def build(w, h):
            items = [
                Item("go", "", (56, 250, 760, 58), "field", "games.example.org", entry["text"], write),
                Item("paste", "Paste", (832, 250, 120, 58)),
                Item("go", "Continue", (968, 250, 160, 58), "primary", enabled=bool(entry["text"])),
            ]
            if self.ui.pad is not None:
                # A controller can type too, though pasting is quicker.
                for row, keys in enumerate(KEYS):
                    for column, key in enumerate(keys):
                        box = (56 + column * 72, 388 + row * 62, 64, 54)
                        items.append(Item(("type", key), key, box, "key"))
                items.append(Item(("type", None), "Delete", (56 + 720, 388, 130, 54), "key"))

            def paint(c):
                self.header(c, "Connect to your library")
                c.paragraph(
                    56,
                    178,
                    "Paste your invite link, or type the web address of the library you were invited to.",
                    900,
                )
                if entry["error"]:
                    c.text(56, 338, entry["error"], 16, WARN, 600, width=w - 112)
                elif self.ui.pad is None:
                    c.text(56, 338, "You only do this once on this computer.", 15, DIM)

            return View("setup", items, paint, focus="go")

        while True:
            choice = await self.choose(build, changed=lambda: (entry["text"], self.ui.pad is None))
            if choice == "paste":
                self.ui.paste()
                continue
            if choice and choice[0] == "type":
                write(entry["text"] + choice[1] if choice[1] else entry["text"][:-1])
                continue
            if choice != "go" or not entry["text"]:
                continue
            try:
                if entry["text"].startswith("http://"):
                    # The owner's private loopback link works for this visit only.
                    return await self.visit(Access.bookmark(entry["text"]))
                origin, invite = pairing.library(entry["text"])
            except Refused as exc:
                entry["error"] = str(exc)
                if entry["text"].startswith("http://"):
                    entry["error"] = "The address must start with https://"
                continue
            self.settings.origin, self.invite = origin, invite
            self.save()
            return None

    invite = ""

    async def change_library(self):
        await asyncio.to_thread(self.grants.forget, self.settings.origin)
        self.settings.origin = self.invite = ""
        self.art.clear()
        self.save()

    def keeper(self, origin):
        """Store each new refresh token before it is needed, or forget it."""

        async def changed(value):
            if value is None:
                await asyncio.to_thread(self.grants.forget, origin)
            elif not await asyncio.to_thread(self.grants.save, origin, value):
                self.toast = "Your keyring is locked, so you'll sign in again next time."

        return changed

    async def session(self):
        """Use the remembered device if there is one. Otherwise pair."""
        origin = self.settings.origin
        remembered = await asyncio.to_thread(self.grants.load, origin)
        if remembered:
            device = pairing.Device(origin, remembered, ca=self.ca, changed=self.keeper(origin))
            try:
                return await self.connect(device, True)
            except SignedOut as exc:
                await asyncio.to_thread(self.grants.forget, origin)
                self.toast = str(exc)
        pair = await self.sign_in()
        if pair:
            try:
                return await self.connect(*pair)
            except SignedOut as exc:
                # The session expired or this device was removed. Sign in again right away.
                await asyncio.to_thread(self.grants.forget, origin)
                self.toast = str(exc)
        return None

    async def sign_in(self):
        """Choose how long to stay signed in, then approve this device in the browser."""
        origin = self.settings.origin
        storage = self.grants.store.name
        keep = {"on": False}
        notice, self.toast = self.toast, ""

        def toggle(_):
            keep["on"] = not keep["on"]

        def build(w, h):
            items = [
                Item(
                    "stay",
                    "Stay signed in on this computer",
                    (56, 262, 760, 72),
                    "choice",
                    f"Uses {storage}. You can remove this computer at any time."
                    if storage
                    else "Needs a system keyring, which this computer doesn't have.",
                    "On" if keep["on"] else "Off",
                    toggle,
                    enabled=bool(storage),
                ),
                Item("go", "Sign in with your browser", (56, 360, 300, 56), "primary"),
                Item("other", "Use another library", (372, 360, 230, 56), "quiet"),
            ]

            def paint(c):
                self.header(c, "Sign in", origin.removeprefix("https://"))
                if notice:
                    c.text(56, 216, notice, 16, WARN, 600, width=w - 112)
                c.text(56, 470, "Your password stays in your browser. This app never sees it.", 15, DIM)

            return View("sign-in", items, paint, cancel="other", focus="go")

        while True:
            choice = await self.choose(build)
            if choice == "stay":
                continue
            if choice == "other":
                await self.change_library()
                return None
            remember = keep["on"] and bool(storage)
            try:
                device = await self.pair(origin, remember)
            except pairing.Declined as exc:
                notice = str(exc)
                continue
            except pairing.Expired as exc:
                notice = str(exc)
                continue
            if device is None:
                continue
            if remember:
                device.changed = self.keeper(origin)
                await device.store(device.refresh)
            return device, remember

    async def pair(self, origin, remember):
        shown = {}
        task = asyncio.create_task(
            pairing.pair(origin, lambda code: shown.update(code=code), remember=remember, ca=self.ca)
        )
        opened = False

        def build(w, h):
            code = shown.get("code")
            items = [Item("cancel", "Cancel", (56, 560, 150, 54))]
            if code:
                label = "Open the page again" if opened else "Open the page"
                items.insert(0, Item("open", label, (56, 486, 250, 54), "primary"))

            def paint(c):
                self.header(c, "Approve this computer", origin.removeprefix("https://"))
                if not code:
                    c.text(w / 2, h / 2 + 60, "Asking the library for a code", 18, DIM, align="center")
                    return
                steps = (
                    "Accept the invitation and sign in in your browser."
                    if self.invite
                    else "Sign in to the library in your browser.",
                    "Open Account there and enter this code.",
                    "Check that the page shows the same code, then approve.",
                )
                for i, text in enumerate(steps):
                    c.fill((56, 212 + i * 42, 28, 28), RAISED, 14)
                    c.text(70, 226 + i * 42, str(i + 1), 14, MINT, 800, align="center")
                    c.text(98, 226 + i * 42, text, 17, INK)
                c.fill((56, 352, 470, 104), PANEL, 18, edge=EDGE)
                c.text(291, 405, code.user_code, 48, MINT, 700, title=True, align="center")

            return View("pair" if code else "asking", items, paint, cancel="cancel", focus="open")

        try:
            while True:
                choice = await self.choose(
                    build,
                    until=task,
                    spin=lambda: None if "code" in shown else self.center(),
                    changed=lambda: "code" in shown,
                )
                if choice is DONE:
                    self.invite = ""
                    return task.result()
                if choice == "cancel":
                    return None
                if choice == "open":
                    # The code is never part of an address. The player types it.
                    self.browse(self.invite or shown["code"].page)
                    opened = True
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task

    async def busy(self, work, text):
        """Wait for a request without freezing the window."""
        task = asyncio.ensure_future(work)

        def build(w, h):
            def paint(c):
                c.text(w / 2, h / 2 + 50, text, 18, DIM, align="center")

            return View("busy", [], paint, hints=())

        try:
            await self.choose(build, until=task, spin=self.center)
            return task.result()
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def connect(self, device, remembered):
        gateway = Gateway(device=device, ca=self.ca, keep=remembered)
        self.api = await self.busy(gateway.__aenter__(), "Connecting to your library")
        await self.inside(gateway)

    async def visit(self, access):
        gateway = Gateway(access, keep=True)
        try:
            self.api = await self.busy(gateway.__aenter__(), "Connecting to your library")
            await self.inside(gateway)
        except (Refused, ProtocolError, aiohttp.ClientError, OSError) as exc:
            await self.dialog(*explain(exc), ("ok", "Back"))

    async def inside(self, gateway):
        try:
            await self.library()
        finally:
            self.api = None
            self.state = {}
            await gateway.__aexit__(None, None, None)

    # Library --------------------------------------------------------------------

    def rate(self):
        """The fastest stream that the display can show, up to 120 pictures a second."""
        refresh = self.player.lib.vx_refresh(self.player.handle) or 60
        # A 119.88 Hz display reports 119 or 120. Allow for that.
        return max((r for r in RATES if r <= refresh + 1), default=min(RATES))

    def games(self):
        """VM games in the order of the web library. Host-only games never appear."""
        chosen = self.settings.fps or self.rate()
        result = {}
        for fps in sorted({r for r in RATES if r <= chosen} | {60}, key=lambda r: (r > chosen, -r)):
            order = self.formats.order(fps, self.settings.codec)
            if not order:
                raise MediaError("No video decoder works on this computer")
            for key, game in catalog(self.state, order[0], fps, self.settings.quality).items():
                result.setdefault(key, game)
        names = {a["id"]: a for a in self.state["apps"] if isinstance(a, dict) and a.get("id") in result}
        favorites, recent = (
            [k for k in self.state.get(name) or [] if isinstance(k, str)]
            for name in ("favorites", "recent")
        )

        def order(key):
            phase = result[key].entry["phase"]
            return (
                phase not in ("paused", "playing"),
                key not in favorites,
                recent.index(key) if key in recent else len(recent),
            )

        return [(names[k], result[k], k in favorites) for k in sorted(result, key=order)]

    async def pictures(self, games):
        """Load covers in the background. Built-in games use the app's own copies."""
        for info, game, _ in games:
            if game.key in self.art:
                continue
            self.art[game.key] = None
            data = None
            if bundled := ui.COVERS.get(game.key):
                with suppress(OSError):
                    data = bundled.read_bytes()
            else:
                path = info.get("hero") or info.get("cover")
                if isinstance(path, str):
                    with suppress(aiohttp.ClientError, Refused, ProtocolError, OSError):
                        data = await self.api.art(path)
            if data:
                self.art[game.key] = await asyncio.to_thread(decode, data)

    def cover(self, key, name):
        return self.art.get(key) or placeholder(name)

    @staticmethod
    def status(entry):
        phase = entry["phase"]
        if phase == "playing" or entry.get("viewer"):
            return "Playing on another screen", "busy"
        if phase == "paused":
            return "Paused. Ready to resume", "live"
        if phase in PREPARING:
            return STAGES[phase], "live"
        return ("Ready to play now", "live") if phase == "ready" else ("", "")

    async def watch(self):
        """Keep the library current. Sign-out ends the page, and brief failures don't."""
        failures = 0
        while True:
            await asyncio.sleep(REFRESH)
            try:
                self.state = await self.api.library()
                self.offline, failures = False, 0
            except SignedOut:
                raise
            except (aiohttp.ClientError, Refused, ProtocolError, OSError):
                failures += 1
                self.offline = failures > 1

    offline = False
    last = None  # The game to return to on the library page.

    async def library(self):
        """The main page. Returns after the player signs out or leaves this library."""
        self.state = await self.busy(self.api.library(), "Opening your library")
        self.offline, self.last = False, None
        while True:
            watch = asyncio.create_task(self.watch())
            pictures = asyncio.create_task(self.pictures(self.games()))
            notice, self.toast = self.toast, ""

            def changed():
                # Rebuild only for changes that the page shows.
                return (
                    self.offline,
                    str([(g.key, self.status(g.entry), favorite) for _, g, favorite in self.games()]),
                    sum(v is not None for v in self.art.values()),
                )

            def build(w, h, notice=notice):
                return self.shelves(w, h, notice)

            try:
                choice = await self.choose(build, until=watch, changed=changed)
                if choice is DONE:
                    watch.result()
            finally:
                for task in (watch, pictures):
                    task.cancel()
                await asyncio.gather(watch, pictures, return_exceptions=True)
                for key in [k for k, v in self.art.items() if v is None]:
                    del self.art[key]
            if choice == "settings":
                await self.options()
            elif choice == "account":
                if await self.account():
                    return
            elif isinstance(choice, tuple):
                action, key = choice
                self.last = key
                try:
                    if action == "more":
                        action = await self.details(key)
                    if action == "play":
                        await self.start(key)
                except (SignedOut, Closed):
                    raise
                except (Refused, MediaError, ProtocolError, aiohttp.ClientError, OSError) as exc:
                    self.player.lib.vx_layers(self.player.handle, False, True)
                    await self.dialog(*explain(exc), ("ok", "Back to library"))
                self.state = await self.busy(self.api.library(), "Opening your library")

    def shelves(self, w, h, notice):
        games = self.games()
        columns = 3 if w >= 1000 else 2
        gap = 24
        each = (w - 112 - gap * (columns - 1)) / columns
        tall = each * 9 / 16 + 74
        items = [
            Item("settings", "Settings", (w - 56 - 120, 34, 120, 44), "quiet"),
        ]
        if self.api.account:
            items.append(Item("account", "Account", (w - 56 - 250, 34, 120, 44), "quiet"))
        for i, (info, game, favorite) in enumerate(games):
            detail, tone = self.status(game.entry)
            x = 56 + (i % columns) * (each + gap)
            y = 196 + (i // columns) * (tall + gap)
            name = str(info.get("name") or game.key)
            items.append(
                Item(
                    ("play", game.key),
                    name,
                    (x, y, each, tall),
                    "card",
                    detail or ("Favorite" if favorite else "Play"),
                    tone,
                    image=self.cover(game.key, name),
                    more=("more", game.key),
                )
            )
        bottom = 196 + -(-len(games) // columns) * (tall + gap) + 50
        name = self.api.me.get("name")

        def paint(c):
            self.header(c, f"Welcome, {name}" if name else "Your library")
            line, tone = f"{len(games)} game{'s' * (len(games) != 1)} ready for this app", DIM
            if self.offline:
                line, tone = "Reconnecting to your library", WARN
            elif notice:
                line, tone = notice, WARN
            c.text(56, 168, line, 16, tone, 600, width=w - 112)
            if not games:
                c.paragraph(
                    56,
                    230,
                    "There are no games for this app yet. Ask the person who invited you to share one.",
                    700,
                )

        focus = ("play", self.last if self.find(self.last) else games[0][1].key) if games else "settings"
        hints = ("A", "Play"), ("X", "More"), ("B", "Top")
        return View("library", items, paint, cancel=None, focus=focus, height=bottom, hints=hints)

    def find(self, key):
        return next(((i, g, f) for i, g, f in self.games() if g.key == key), None)

    async def details(self, key):
        """One game: play it, mark it or end its saved session."""
        while found := self.find(key):
            info, game, favorite = found
            name = str(info.get("name") or key)
            detail, _ = self.status(game.entry)
            paused = game.entry["phase"] == "paused" and game.entry.get("session")

            def build(w, h, name=name, detail=detail, paused=paused, favorite=favorite, game=game):
                labels = [("play", "Resume" if paused else "Play", "primary")]
                labels.append(("favorite", "Remove favorite" if favorite else "Add to favorites", "button"))
                if paused:
                    labels.append(("end", "End game", "button"))
                labels.append((None, "Back", "quiet"))
                items, x = [], 56
                for result, label, kind in labels:
                    width = 120 + len(label) * 7
                    items.append(Item(result or "back", label, (x, h - 130, width, 54), kind))
                    x += width + 14
                mode = game.mode

                def paint(c):
                    c.picture(self.cover(key, name), (0, 0, w, h), 1, shade=235)
                    c.logo(56, 38, 34)
                    c.text(56, h - 236, name, 46, INK, 700, title=True, width=w * 0.7)
                    text = f"{mode.height}p · {mode.fps} fps · {NAMES[mode.codec]}"
                    c.text(56, h - 184, f"{detail} · {text}" if detail else text, 17, DIM, 600)

                return View("game", items, paint, cancel="back", focus="play")

            choice = await self.choose(build)
            if choice in ("play", "back"):
                return choice
            if choice == "favorite":
                await self.busy(self.api.favorite(key, not favorite), "Saving")
            elif choice == "end":
                sure = await self.dialog(
                    f"End {name}?",
                    "This discards the paused game. Anything you didn't save in the game is lost.",
                    ("end", "End game"),
                    ("keep", "Keep it"),
                )
                if sure == "end":
                    await self.busy(self.api.end(game.entry["session"]), "Ending the game")
            self.state = await self.busy(self.api.library(), "Opening your library")
        return "back"

    async def account(self):
        """Returns True after signing out or leaving."""
        me = self.api.me
        kept = self.api.keep

        def build(w, h):
            items = [
                Item("manage", "Manage devices in browser", (56, 330, 300, 54)),
                Item("out", "Sign out", (372, 330, 150, 54)),
                Item("switch", "Use another library", (538, 330, 230, 54)),
                Item("back", "Back", (784, 330, 120, 54), "quiet"),
            ]

            def paint(c):
                self.header(c, str(me.get("name") or "Account"), self.api.origin.removeprefix("https://"))
                text = (
                    f"This computer stays signed in, using {self.grants.store.name}."
                    if kept
                    else "You'll be signed out when you close the app."
                )
                c.text(56, 226, text, 17, INK)
                c.text(56, 262, "To switch accounts, sign out here and sign in as someone else.", 15, DIM)

            return View("account", items, paint, cancel="back", focus="back")

        while True:
            choice = await self.choose(build)
            if choice == "manage":
                self.browse(self.api.origin + "/account")
            elif choice == "back":
                return False
            else:
                sure = await self.dialog(
                    "Sign out of this computer?",
                    "A paused game stays in your library. You'll need your browser to sign in again.",
                    ("out", "Sign out"),
                    ("stay", "Stay signed in"),
                )
                if sure != "out":
                    continue
                try:
                    await self.busy(self.api.sign_out(), "Signing out")
                except (SignedOut, aiohttp.ClientError, Refused, OSError) as exc:
                    if not isinstance(exc, SignedOut):
                        await self.dialog(
                            "Signed out here only",
                            "The library couldn't be reached. Open Account in your browser and remove "
                            "this computer there.",
                            ("ok", "OK"),
                        )
                if choice == "switch":
                    await self.change_library()
                return True

    # Settings -------------------------------------------------------------------

    def cycle(self, name, values):
        def step(direction):
            current = getattr(self.settings, name)
            index = values.index(current) if current in values else 0
            setattr(self.settings, name, values[(index + direction) % len(values)])
            self.apply(name)
            self.save()

        return step

    def apply(self, name):
        """Use a changed setting at once where that is possible."""
        settings, player = self.settings, self.player
        if name == "vsync":
            player.lib.vx_swap(player.handle, settings.vsync)
            player.describe()
        elif name == "volume":
            player.lib.vx_volume(player.handle, settings.volume)
        elif name == "output" and not player.sound(settings.output or None) and settings.output:
            player.sound()
        elif name == "decoder":
            player.decoder = settings.decoder
            backends = BACKENDS if settings.decoder == "auto" else ("cpu",)
            self.formats = Formats(
                {
                    codec: usable
                    for codec, found in self.every.found.items()
                    if (usable := [b for b in found if b in backends])
                }
            )

    def choices(self):
        outputs = ["", *self.player.sounds()]
        s = self.settings
        rate = f"Automatic ({self.rate()} fps)"
        return (
            (
                "fps",
                "Frame rate",
                "Automatic follows your display",
                f"{s.fps} fps" if s.fps else rate,
                (0, *RATES),
            ),
            (
                "quality",
                "Picture quality",
                "Lower it if the picture stutters on a slow connection",
                QUALITY[s.quality],
                tuple(QUALITY),
            ),
            (
                "codec",
                "Video format",
                "Automatic uses the best one this computer can decode",
                CODEC[s.codec],
                tuple(CODEC),
            ),
            (
                "decoder",
                "Decoder",
                "Choose CPU if the picture is corrupted",
                "Automatic" if s.decoder == "auto" else "CPU",
                ("auto", "cpu"),
            ),
            (
                "fullscreen",
                "Play in full screen",
                "F11 changes it at any time",
                "On" if s.fullscreen else "Off",
                (False, True),
            ),
            (
                "vsync",
                "Vertical sync",
                "Stops tearing, with slightly more delay",
                "On" if s.vsync else "Off",
                (False, True),
            ),
            ("muted", "Sound", "", "Off" if s.muted else "On", (False, True)),
            ("volume", "Volume", "", f"{s.volume}%", tuple(range(0, 101, 10))),
            (
                "output",
                "Sound output",
                "Your computer's default is used if it is unplugged",
                s.output or "Computer's default",
                outputs,
            ),
        )

    async def options(self):
        def build(w, h):
            items = [Item("back", "Back", (w - 56 - 110, 34, 110, 44), "quiet")]
            for i, (name, label, detail, value, values) in enumerate(self.choices()):
                items.append(
                    Item(
                        ("setting", name),
                        label,
                        (56, 168 + i * 78, w - 112, 68),
                        "choice",
                        detail,
                        value,
                        self.cycle(name, list(values)),
                    )
                )

            def paint(c):
                self.header(c, "Settings")
                hardware = [NAMES[k] for k in self.formats.found if self.formats.hardware(k)]
                text = "This computer's graphics chip decodes " + ", ".join(hardware) + "."
                y = 168 + 78 * 9 + 24
                c.text(56, y, text if hardware else "Video is decoded by the CPU.", 14, DIM, width=w - 112)

            return View(
                "settings", items, paint, cancel="back", focus=("setting", "fps"), height=168 + 78 * 9 + 70
            )

        while await self.choose(build) != "back":
            pass

    # Play -----------------------------------------------------------------------

    async def start(self, key):
        found = self.find(key)
        if not found:
            raise Refused("This game is no longer available.")
        info, game, _ = found
        name = str(info.get("name") or key)
        stage = {"text": "Opening " + name}
        question = {}

        def progress(phase):
            stage["text"] = STAGES.get(phase, stage["text"])

        async def confirm():
            # Ask on the main page, while this request waits for the answer.
            question["answer"] = asyncio.get_running_loop().create_future()
            return await question["answer"]

        def build(w, h):
            items = [Item("cancel", "Cancel", (56, h - 130, 150, 54))]

            def paint(c):
                c.picture(self.cover(key, name), (0, 0, w, h), 1, shade=235)
                c.logo(56, 38, 34)
                c.text(56, h - 236, name, 46, INK, 700, title=True, width=w * 0.7)
                c.text(56, h - 184, stage["text"], 18, MINT, 600)

            return View("prepare", items, paint, cancel="cancel")

        # Check the decoder before asking for a machine.
        self.player.configure(game.mode)
        task = asyncio.create_task(self.api.prepare(game, confirm=confirm, progress=progress))
        try:
            while True:
                choice = await self.choose(
                    build,
                    until=lambda: question or task.done(),
                    spin=lambda: (250, self.ui.canvas.height - 103),
                    changed=lambda: stage["text"],
                )
                if choice is DONE and not question:
                    command = task.result()
                    break
                if question:
                    answer = question.pop("answer")
                    reply = await self.dialog(
                        f"Move {name} to this screen?",
                        "It is playing on another screen. That screen will disconnect, and the game "
                        "continues here.",
                        ("move", "Move it here"),
                        ("no", "Leave it"),
                        until=task,
                    )
                    if reply == "no":
                        return
                    if not answer.done():
                        answer.set_result(reply == "move")
                    continue
                if choice == "cancel":
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    await self.busy(self.api.cancel(game), "Cancelling")
                    return
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        await self.playing(game, name, command)

    async def playing(self, game, name, command):
        player, settings = self.player, self.settings
        lib, handle = player.lib, player.handle
        overlay = Overlay(self, name)
        entered = settings.fullscreen and not self.is_fullscreen()
        if entered:
            self.fullscreen()
        lib.vx_typing(handle, False)
        lib.vx_awake(1)
        player.decoder = settings.decoder
        formats = self.formats.order(game.mode.fps, settings.codec)
        task = asyncio.create_task(
            play(
                self.api,
                game,
                player,
                muted=settings.muted,
                command=command,
                overlay=overlay,
                formats=formats,
                notify=overlay.notify,
                tries=40,  # About two minutes. The player can leave at any time.
            )
        )
        try:
            # Playback reads the window's events while it is connected.
            while not task.done():
                if overlay.waiting:
                    choice = await self.reconnecting(overlay, name, task)
                    if choice == "leave":
                        return
                await asyncio.sleep(0.02)
            if task.result().closed:
                raise Closed
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            player.silence()
            lib.vx_awake(0)
            lib.vx_layers(handle, False, True)
            if entered and self.is_fullscreen():
                self.fullscreen()
            lib.vx_title(handle, b"Virtax Gaming")

    def is_fullscreen(self):
        return bool(self.player.lib.vx_is_fullscreen(self.player.handle))

    async def reconnecting(self, overlay, name, task):
        def build(w, h):
            items = [Item("leave", "Back to library", (w / 2 - 110, h / 2 + 90, 220, 54))]

            def paint(c):
                c.fill((w / 2 - 260, h / 2 - 130, 520, 300), PANEL, 20, edge=EDGE)
                c.text(w / 2, h / 2 + 10, "Reconnecting", 26, INK, 700, title=True, align="center")
                c.text(w / 2, h / 2 + 48, "Your game is paused and safe.", 16, DIM, align="center")

            return View("reconnect", items, paint, cancel="leave", clear=True)

        return await self.choose(
            build,
            until=lambda: overlay.back.is_set() or task.done(),
            spin=lambda: self.center(-60),
        )


class Overlay:
    """The menu over a running game. Every held key is released before it opens."""

    def __init__(self, app, name):
        self.app, self.name = app, name
        self.visible = self.waiting = self.stats = False
        self.back = asyncio.Event()
        self.playback = None
        self.figures = ""
        self.count = self.since = 0
        # Keep the preparation page until the first picture is on screen.
        self.covered = True

    def notify(self, text):
        self.waiting = bool(text)
        if text:
            self.visible = False
            self.back.clear()
        else:
            self.back.set()
            self.covered = True

    def layers(self):
        app = self.app
        app.player.lib.vx_layers(app.player.handle, True, self.visible or self.stats)

    def status(self, playback):
        """Called about once a second and for the first picture of each connection."""
        self.playback = playback
        if self.covered:
            self.covered = False
            self.layers()
        now = time.monotonic()
        if self.since and now > self.since and playback.frames >= self.count:
            fps = (playback.frames - self.count) / (now - self.since)
            mode, player = playback.stream.mode, self.app.player
            self.figures = (
                f"{player.height}p · {fps:.0f} fps · {NAMES[mode.codec]} · "
                f"{'CPU' if player.backend == 'cpu' else 'GPU'} decoder"
            )
        self.count, self.since = playback.frames, now
        if self.stats or self.visible:
            self.draw()

    def draw(self):
        if self.visible:
            self.app.ui.show(self.menu)
        elif self.stats:
            self.app.ui.show(self.strip)
            self.layers()

    def strip(self, w, h):
        def paint(c):
            wide = c.measure(self.figures, 14, 600) + 28
            c.fill((16, 16, wide, 34), PANEL, 10)
            c.text(30, 33, self.figures, 14, INK, 600)

        return View("stats", [], paint, clear=True, hints=())

    def open(self, playback):
        self.playback = playback
        self.visible = True
        self.app.ui.pad = None
        self.app.ui.show(self.menu)

    def close(self):
        self.visible = False
        if self.stats:
            self.app.ui.show(self.strip)
        self.layers()
        self.app.player.lib.vx_typing(self.app.player.handle, False)

    def menu(self, w, h):
        s, playback = self.app.settings, self.playback
        width, x = 460, (w - 460) / 2
        rows = [
            Item("resume", "Resume", kind="primary"),
            Item(
                "mute",
                "Sound",
                kind="choice",
                value="Off" if playback.muted else "On",
                adjust=self.turn("mute"),
            ),
            Item("volume", "Volume", kind="choice", value=f"{s.volume}%", adjust=self.turn("volume")),
            Item(
                "full",
                "Full screen",
                kind="choice",
                value="On" if self.app.is_fullscreen() else "Off",
                adjust=self.turn("full"),
            ),
            Item(
                "stats",
                "Show statistics",
                kind="choice",
                value="On" if self.stats else "Off",
                adjust=self.turn("stats"),
            ),
            Item("leave", "Pause and go to library"),
        ]
        if playback.controls.flight:
            del rows[1:3]  # This game is silent.
        height = 112 + len(rows) * 62
        y = (h - height) / 2
        for i, row in enumerate(rows):
            row.box = (x + 28, y + 88 + i * 62, width - 56, 52)

        def paint(c):
            c.fill((x, y, width, height), PANEL, 20, edge=EDGE)
            c.text(x + 28, y + 38, self.name, 22, INK, 700, title=True, width=width - 56)
            c.text(x + 28, y + 66, self.figures or "The game keeps running", 13.5, DIM, width=width - 56)

        return View("overlay", rows, paint, cancel="resume", focus="resume", clear=True)

    def turn(self, name):
        def step(direction):
            self.pending = name, direction

        return step

    pending = None

    async def act(self, result):
        app = self.app
        if result is CANCEL:
            result = "resume"
        if self.pending:
            name, direction = self.pending
            self.pending = None
            if name == "mute":
                self.playback.muted = app.settings.muted = not self.playback.muted
                await self.playback.audio_mode()
            elif name == "volume":
                app.settings.volume = max(0, min(100, app.settings.volume + direction * 10))
                app.apply("volume")
            elif name == "full":
                app.fullscreen()
            elif name == "stats":
                self.stats = not self.stats
            app.save()
            app.ui.show(self.menu)
        elif result == "resume":
            self.close()
        elif result == "leave":
            return "leave"
        return None

    async def event(self, kind, values):
        if kind in (8, 12):
            self.app.ui.show(self.menu)
            return None
        if kind == 1 and values[1] and values[0] == 69:  # F12 closes the menu it opened.
            return await self.act("resume")
        result = self.app.ui.event(kind, values) if kind in (1, 2, 3, 4) else None
        return await self.act(result) if result is not None else None

    async def tick(self, now):
        result = self.app.ui.tick(now)
        return await self.act(result) if result is not None else None


def decode(data):
    """Art comes from the library, so limit what an image may cost."""
    try:
        with Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "WEBP")) as image:
            if image.width * image.height > 40_000_000:
                return None
            image.draft("RGB", (1280, 720))
            image = image.convert("RGB")
            image.thumbnail((1920, 1080))
            return Art(image)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None


PLACEHOLDERS = {}


def placeholder(name):
    """A quiet picture with the game's initial, until its art loads."""
    if name not in PLACEHOLDERS:
        canvas = ui.Canvas(960, 540, 1)
        canvas.fill((0, 0, 960, 540), RAISED, 1)
        canvas.text(480, 270, name[:1].upper(), 220, EDGE, 700, title=True, align="center")
        PLACEHOLDERS[name] = Art(canvas.image.convert("RGB"))
    return PLACEHOLDERS[name]
