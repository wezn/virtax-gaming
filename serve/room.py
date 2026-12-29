"""Admission, seats and immutable handoffs for one moment.

Membership changes happen before any await. Only the owner of a seat may
send input. A separate per-seat lock covers both replacement and reporting.
"""

import asyncio
import logging
import secrets
import time
from collections import deque
from dataclasses import dataclass, field

from . import bundle, cases, library
from .game import Frame, Game, Point, milliseconds, power_ok

log = logging.getLogger(__name__)
SLOTS = 3
MAX_QUEUE = 12
MAX_REPORTS = 6
MAX_ATTEMPTS = 12
VIEW_SECONDS = 8 * 60
GRACE = 45
DEFAULT_PROMPT = "I fixed the gate. Can you still dash through it?"
ALIASES = ("Nova", "Pip", "Echo", "Sol", "Rook", "Ivy", "Finch", "Juno", "Ash", "Ori", "Jet", "Lux")


class Refused(Exception):
    """An expected, safe-to-display error."""

    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


def text(value, limit):
    if not isinstance(value, str) or len(value) > limit:
        raise Refused(f"Use up to {limit} characters.", 400)
    return " ".join(value.split())


def new_key():
    return secrets.token_urlsafe(32)


def secret_equal(a, b):
    return isinstance(a, str) and a.isascii() and bool(b) and secrets.compare_digest(a, b)


def until(deadline):
    return round((time.time() + deadline - time.monotonic()) * 1000)


def point_info(p: Point):
    return {
        "tick": p.state["tick"],
        "field": p.state["field"],
        "sha": p.first.sha,
        "pulses": p.state.get("pulses"),
        "capture_ms": p.capture_ms,
        "gpu_bytes": p.gpu_bytes,
        "allocated": p.allocated,
        "id": p.name,
    }


@dataclass
class Player:
    name: str
    ticket: str = field(default_factory=new_key, repr=False)
    created: float = field(default_factory=time.monotonic)
    until: float = 0
    seat: int = 0
    attempts: int = 0
    sockets: int = 0
    seen: float = field(default_factory=time.monotonic)
    reported: str = ""


@dataclass
class Seat:
    number: int
    game: Game
    player: Player | None = None
    op: str = ""
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass
class Report:
    id: str
    author: str
    note: str
    point: Point
    when: int
    route: tuple[int, ...] = ()
    kept: int = 0
    results: dict = field(default_factory=dict)
    screens: dict[str, Frame] = field(default_factory=dict)

    def view(self):
        s = self.point.state
        return {
            "id": self.id,
            "author": self.author,
            "note": self.note,
            "when": self.when,
            "outcome": s["outcome"],
            "power": s.get("power"),
            "actor": s.get("actor"),
            "route": self.route,
            "kept": self.kept,
            "score": s.get("score"),
            "results": self.results,
            "handoff": point_info(self.point),
        }


class Room:
    def __init__(self, studio, point, prompt):
        self.studio = studio
        self.engine = studio.engine
        self.point = point
        self.prompt = prompt
        self.invite = new_key()
        self.players: dict[str, Player] = {}
        self.waiting: deque[Player] = deque()
        self.seats: list[Seat] = []
        self.reports: dict[str, Report] = {}
        self.until = 0.0
        self.preparing = True
        self.closed = False
        self.count = 0
        self.runs = 0
        self.elapsed_ms = 0
        self.pending = 0

    def notify(self):
        self.studio.notify()

    async def prepare(self):
        t = time.monotonic()
        # The worker serializes mutations. Make readiness and resource cost explicit.
        for n in range(1, SLOTS + 1):
            replica = await self.engine.restore(self.point)
            replica.changed = self.notify
            self.seats.append(Seat(n, replica))
            self.notify()
        self.elapsed_ms = milliseconds(t)
        self.until = time.monotonic() + self.studio.lifetime
        self.preparing = False
        self.notify()

    def admit(self, invite, existing):
        if (
            self.closed
            or self.preparing
            or not secret_equal(invite, self.invite)
            or time.monotonic() >= self.until
        ):
            raise Refused("This moment has closed. Ask the creator for a new link.", 410)
        if isinstance(existing, str) and existing in self.players:
            return self.players[existing]
        if len(self.waiting) >= MAX_QUEUE:
            raise Refused("The queue is full. Try the same link a little later.", 429)
        name = ALIASES[self.count % len(ALIASES)]
        if self.count >= len(ALIASES):
            name += f" {self.count // len(ALIASES) + 1}"
        player = Player(name)
        self.players[player.ticket] = player
        self.waiting.append(player)
        self.count += 1
        self.assign()
        return player

    def assign(self):
        for seat in self.seats:
            if self.closed or not self.waiting or time.monotonic() >= self.until:
                break
            if not seat.player and not seat.op and not seat.game.dead:
                p = self.waiting.popleft()
                p.seat = seat.number
                p.until = min(self.until, time.monotonic() + VIEW_SECONDS)
                seat.player = p
        self.notify()

    async def refresh(self, seat):
        prior = seat.game
        # A departed player's VM can release its resources before replacement.
        # A player retrying their own move keeps the previous game on failure.
        if not seat.player:
            await prior.close()
        game = await self.engine.restore(self.point)
        game.changed = self.notify
        seat.game = game
        if not prior.dead:
            await prior.close()

    async def replenish(self, seat):
        """Replace a vacated game under the seat lock. Only a verified game can rejoin the queue."""
        seat.op = "restoring"
        self.notify()
        try:
            await self.refresh(seat)
        except BaseException:
            seat.op = "offline"
            self.notify()
            raise
        seat.op = ""
        self.assign()

    async def recover(self, seat):
        async with seat.lock:
            if self.closed or time.monotonic() >= self.until or seat.player or seat.op != "offline":
                raise Refused("Only an unavailable seat can be restored.")
            await self.replenish(seat)

    async def release(self, p: Player):
        if self.closed or self.players.get(p.ticket) is not p:
            return
        if not p.seat:
            self.waiting.remove(p)
            del self.players[p.ticket]
            self.notify()
            return
        seat = self.seats[p.seat - 1]
        async with seat.lock:
            if seat.player is not p or self.closed:
                return
            del self.players[p.ticket]
            seat.player = None
            if seat.game.broken or seat.game.state["outcome"] != "ready" or p.attempts:
                await self.replenish(seat)
            else:
                self.assign()

    async def action(self, p, op, request):
        if self.closed or time.monotonic() >= self.until or self.players.get(p.ticket) is not p:
            raise Refused("This seat is closed.", 410)
        if op == "leave":
            await self.release(p)
            return
        if not p.seat:
            raise Refused("Waiting for a seat.")
        seat = self.seats[p.seat - 1]
        if seat.player is not p or time.monotonic() >= p.until:
            raise Refused("This seat has expired.", 410)
        if seat.lock.locked() or seat.op:
            raise Refused("Your last move is still in progress.")
        if p.reported:
            raise Refused("This run has already been returned.")
        pack = self.engine.bundle
        if op not in ("move" if pack else "dash", "retry", "report"):
            raise Refused("Unknown player action.", 400)
        async with seat.lock:
            game = seat.game
            ready = not game.broken and game.state["outcome"] == "ready"
            if game.broken and op != "retry":
                raise Refused("The last input could not be confirmed. Try again from the shared start.")
            if op == "dash" and (not ready or not power_ok(request.get("power"))):
                raise Refused("Choose a power from 10 to 100 in steps of 5.", 400)
            moved = game.state["tick"] - self.point.state["tick"]
            limit = bundle.MAX_PLAY if pack else MAX_ATTEMPTS
            if pack and op == "move":
                if not pack.accepts(request.get("button")):
                    raise Refused("Choose a game button.", 400)
                if not ready or moved >= bundle.MAX_PATH or p.attempts >= limit:
                    raise Refused("This route has finished.")
            if pack and op in ("report", "retry") and not moved and not game.broken:
                raise Refused("Play a move first.")
            if not pack and op != "dash" and ready:
                raise Refused("Play a dash first.")
            if op == "retry" and p.attempts >= limit:
                raise Refused("Attempt limit reached. Send this run or free the seat.")
            seat.op = op
            self.notify()
            try:
                if op in ("dash", "move"):
                    p.attempts += 1
                    await game.act(op, request["button" if pack else "power"])
                    if not moved:
                        self.runs += 1
                elif op == "retry":
                    await self.refresh(seat)
                else:
                    await self.report(p, game, text(request.get("note", ""), 240))
            finally:
                seat.op = ""
                self.notify()

    async def report(self, p, game, note):
        if len(self.reports) + self.pending >= MAX_REPORTS:
            raise Refused("The creator's report shelf is full.")
        self.pending += 1
        try:
            handoff = await game.capture()
            report = Report(secrets.token_hex(5), p.name, note, handoff, int(time.time() * 1000))
            if self.engine.bundle:
                report.route = tuple(value for _, value in handoff.commands[len(self.point.commands) :])
            self.reports[report.id] = report
            p.reported = report.id
            p.until = min(p.until, time.monotonic() + GRACE)
        finally:
            self.pending -= 1

    async def expire(self):
        for p in list(self.players.values()):
            t = time.monotonic()
            if (not p.sockets and t - p.seen >= GRACE) or (p.seat and t >= p.until):
                await self.release(p)

    def view(self, p: Player | None):
        info = {
            "prompt": self.prompt,
            "queued": len(self.waiting),
            "runs": self.runs,
            "returns_full": len(self.reports) + self.pending >= MAX_REPORTS,
            "expires": until(self.until) if self.until else None,
            "tick": self.point.state["tick"],
            "preparing": self.preparing,
        }
        if p:
            info.update(
                player=p.name,
                seat=p.seat,
                attempts=p.attempts,
                limit=bundle.MAX_PLAY if self.engine.bundle else MAX_ATTEMPTS,
                reported=bool(p.reported),
                position=0 if p.seat else list(self.waiting).index(p) + 1,
                deadline=until(p.until) if p.until else None,
            )
            if p.seat:
                s = self.seats[p.seat - 1]
                info.update(game=s.game.public(), op=s.op)
            return info
        seats = [
            {
                "number": s.number,
                "name": s.player.name if s.player else None,
                "op": s.op,
                "attempts": s.player.attempts if s.player else 0,
                "reported": bool(s.player and s.player.reported),
                "game": s.game.public(),
                "ready_ms": s.game.ready_ms,
                "machine": s.game.name,
            }
            for s in self.seats
        ]
        return info | {
            "invite": self.invite if not self.preparing and not self.closed else "",
            "seats": seats,
            "reports": [r.view() for r in reversed(list(self.reports.values()))],
            "start": point_info(self.point),
            "warm_ms": self.elapsed_ms,
            "joined": self.count,
        }

    async def close(self):
        self.closed = True
        self.notify()
        for seat in self.seats:
            async with seat.lock:
                await seat.game.close()
        for report in self.reports.values():
            await self.engine.discard(report.point)
        await self.engine.discard(self.point)
        self.players.clear()
        self.waiting.clear()


class Studio:
    def __init__(self, engine, *, lifetime=2700):
        self.engine = engine
        self.bundle = engine.bundle
        self.lifetime = lifetime
        self.secret = new_key()
        self.wall_key = new_key()
        self.room: Room | None = None
        self.source: Game | None = None
        self.begin: Point | None = None
        self.inspection: Game | None = None
        self.focus = ""
        self.presenting = ""
        self.busy = ""
        self.events: set[asyncio.Event] = set()
        self.started = time.time()
        self.error = ""
        self.stage = "boot"
        self.archived = False

    def notify(self):
        for event in self.events:
            event.set()

    async def boot(self, saved=None):
        self.stage = "boot"
        self.error = ""
        self.notify()
        try:
            if saved:
                await self.reopen(saved)
            else:
                self.source = await self.engine.start()
                self.source.changed = self.notify
                self.stage = "capture"
                self.notify()
                self.begin = await self.source.capture()
            self.stage = "ready"
        except Exception:
            log.exception("Startup failed")
            self.stage = "error"
            self.error = "Could not start the game. Check the server log and run the setup check."
            raise
        finally:
            self.notify()

    async def reopen(self, saved):
        self.archived = True
        self.stage = "reopen"
        self.notify()
        meta = saved.meta
        self.begin = await saved.point(self.engine, "start")
        run = await saved.point(self.engine, "run")
        self.source = await self.engine.restore(self.begin)
        self.room = Room(self, self.begin, meta["prompt"])
        self.room.closed = True
        self.room.preparing = False
        report = Report(meta["id"], meta["author"], meta["note"], run, meta["when"], kept=meta["bytes"])
        if self.bundle:
            report.route = tuple(v for _, v in run.commands[len(self.begin.commands) :])
        self.room.reports[report.id] = report
        await self.review(report)

    def authorize(self, ticket):
        if secret_equal(ticket, self.secret):
            return None  # Only an exact creator credential can select this role.
        if self.room and not self.room.closed and isinstance(ticket, str):
            p = self.room.players.get(ticket)
            if p:
                return p
        raise Refused("This session is no longer active.", 401)

    def find(self, report_id):
        if not self.room or not isinstance(report_id, str) or report_id not in self.room.reports:
            raise Refused("Report not found.", 404)
        return self.room.reports[report_id]

    def present(self, report_id, view):
        """Only an explicitly selected, currently open return can replace the OBS grid."""
        if not self.inspection or self.focus != report_id or self.archived:
            raise Refused("Open a live return before showing it on stream.")
        report = self.find(report_id)
        if view not in ("", "run", "patch", "tide"):
            raise Refused("Unknown stream view.", 400)
        if view in ("patch", "tide"):
            result = "cleared" if view == "tide" else "original" if self.bundle else "patched"
            if result not in report.screens or report.results.get("diverged"):
                raise Refused("Finish this comparison before showing it on stream.")
        self.presenting = view
        self.notify()

    def review_wall(self):
        # Build a separate, small payload. A report includes a private note, local
        # archive identifiers and worker state that must never reach a browser source.
        report = self.find(self.focus)
        start = self.room.point
        run = report.point
        mode = self.presenting
        view = {
            "mode": mode,
            "author": report.author,
            "start": start.state["tick"],
            "power": run.state.get("power"),
            "moves": len(report.route),
        }
        frames = {}

        def panel(channel, state, frame):
            frames[channel] = frame
            keys = ("tick", "wind", "score", "outcome", "tested", "blocked", "passed", "testing")
            return {"channel": channel} | {k: state[k] for k in keys if k in state}

        def trial(channel, name):
            # Keep the audience on the known shared frame while the VM boots.
            result = report.results.get(name, {})
            return panel(channel, result, report.screens.get(name, start.first))

        if mode == "run" or self.bundle:
            view["left"] = panel(8, run.state, run.first)
        else:
            view["left"] = trial(5, "original")
        if mode == "run":
            view["right"] = panel(4, self.inspection.state, self.inspection.frame)
            view["playing"] = self.inspection.busy
        elif self.bundle:
            view["right"] = trial(5, "original")
        elif mode == "tide":
            view["right"] = trial(7, "cleared")
        else:
            view["right"] = trial(6, "patched")
        return view, frames

    def wall(self):
        """The local OBS source gets no host authority, player tickets or free-form notes."""
        data = {
            "role": "wall",
            "game": self.bundle.public() if self.bundle else None,
            "hardware": self.engine.hardware,
            "engine": self.engine.label,
            "stage": self.stage,
            "error": self.error,
            "source": self.source.public() if self.source else None,
            "room": None,
        }
        frames = {0: self.source.frame} if self.source else {}
        r = self.room
        if r and not r.closed and not r.preparing:
            if self.presenting and self.inspection:
                data["review"], frames = self.review_wall()
                del data["source"]
                return data, frames
            data["room"] = {
                "tick": r.point.state["tick"],
                "field": r.point.state["field"],
                "runs": r.runs,
                "queued": len(r.waiting),
                "prompt": r.prompt,
                "seats": [
                    {
                        "number": seat.number,
                        "name": seat.player.name if seat.player else None,
                        "game": seat.game.public(),
                        "op": seat.op,
                    }
                    for seat in r.seats
                ],
            }
            frames.update({seat.number: seat.game.frame for seat in r.seats})
        return data, frames

    def view(self, player):
        data = {
            "role": "player" if player else "creator",
            "game": self.bundle.public() if self.bundle else None,
            "hardware": self.engine.hardware,
            "engine": self.engine.label,
            "stage": self.stage,
            "error": self.error,
            "room": self.room.view(player) if self.room else None,
        }
        frames = {}
        if player:
            if player.seat:
                frames[0] = self.room.seats[player.seat - 1].game.frame
            else:
                frames[0] = self.room.point.first
        else:
            data.update(
                busy=self.busy,
                focus=self.focus,
                presenting=self.presenting,
                capacity=SLOTS,
                inspection=None,
                source=None,
                archived=self.archived,
            )
            if self.source and self.source.state:
                s = self.source
                data["source"] = s.public() | {
                    "name": s.name,
                    "renderer": s.state["renderer"],
                    "process": s.state["nonce"],
                    "boot_ms": s.ready_ms,
                }
                frames[0] = s.frame
            if self.room:
                for seat in self.room.seats:
                    frames[seat.number] = seat.game.frame
            if self.inspection:
                frames[4] = self.inspection.frame
                data["inspection"] = self.inspection.public() | {
                    "name": self.inspection.name,
                    "ready_ms": self.inspection.ready_ms,
                }
            if self.focus:
                report = self.find(self.focus)
                if self.bundle:
                    frames[8] = report.point.first
                for i, k in enumerate(("original", "patched", "cleared"), start=5):
                    if k in report.screens:
                        frames[i] = report.screens[k]
        return data, frames

    async def leave_review(self):
        if self.presenting:
            self.presenting = ""
            self.notify()
        if self.inspection:
            await self.inspection.close()
        self.inspection = None
        self.focus = ""

    async def end(self):
        await self.leave_review()
        if self.room:
            await self.room.close()
        self.room = None
        self.notify()

    async def share(self, prompt):
        if self.room or self.source.state["outcome"] != "ready":
            raise Refused("Start from an open runway with no live room.")
        point = await self.source.capture()
        self.room = Room(self, point, prompt or (self.bundle.challenge if self.bundle else DEFAULT_PROMPT))
        self.notify()
        try:
            await self.room.prepare()
        except BaseException:
            await self.end()
            raise

    async def review(self, report):
        await self.leave_review()
        self.focus = report.id
        self.notify()
        try:
            self.inspection = await self.engine.restore(report.point)
            self.inspection.changed = self.notify
        except BaseException:
            self.focus = ""
            raise

    async def verify(self, report, *, clear=False):
        if report.id != self.focus or not self.inspection:
            raise Refused("Open this run first.")
        if clear:
            if not report.results.get("original", {}).get("tested") or "diverged" in report.results:
                raise Refused("Reproduce this run first.")
            report.results.pop("cleared", None)
            report.screens.pop("cleared", None)
        else:
            report.results.clear()
            report.screens.clear()
        if self.presenting:
            self.presenting = "tide" if clear else "patch"
            self.notify()

        def update(key, replica, result):
            report.screens[key] = replica.frame
            report.results[key] = result or {"testing": True}
            self.notify()

        try:
            if self.bundle:
                await cases.follow(self.engine, self.room.point, report.point, update)
            elif clear:
                await cases.without_tide(self.engine, self.room.point, report.point.state["power"], update)
            else:
                await cases.compare(self.engine, self.room.point, report.point, update)
        except Exception:
            if self.presenting:
                self.presenting = "run"
            if clear:
                report.results.pop("cleared", None)
                report.screens.pop("cleared", None)
            else:
                report.results["diverged"] = True
            raise

    async def command(self, ticket, body):
        if type(body) is not dict or not isinstance(body.get("op"), str):
            raise Refused("Expected an action.", 400)
        p = self.authorize(ticket)
        op = body["op"]
        if p:
            await self.room.action(p, op, body)
            return
        if op == "present" and body.get("view") == "":
            # An operator can cut back to the grid even during a slow replay.
            self.present(body.get("id"), "")
            return
        if self.stage != "ready" or self.busy:
            raise Refused("The studio is busy.")
        if self.archived and op not in ("test", "control", "move", "jump", "take"):
            raise Refused("This is a private saved review.")
        self.busy = op
        self.notify()
        try:
            if self.bundle and op in ("dash", "pulse", "jump", "control"):
                raise Refused("Unsupported action for this game.", 400)
            if op == "share":
                await self.share(text(body.get("prompt", ""), 112))
            elif op == "move" and self.bundle:
                game = self.inspection or self.source
                limit = (
                    self.find(self.focus).point.state["tick"] + bundle.MAX_REVIEW
                    if self.inspection
                    else bundle.MAX_SOURCE
                )
                if not self.bundle.accepts(body.get("button")):
                    raise Refused("Choose a game button.", 400)
                if game.state["tick"] >= limit or game.state["outcome"] != "ready":
                    raise Refused("This route has finished.")
                await game.act("move", body["button"])
            elif op == "end":
                await self.end()
            elif op == "reset":
                game = await self.engine.restore(self.begin)
                game.changed = self.notify
                prior, self.source = self.source, game
                await prior.close()
            elif op in ("pulse", "dash"):
                if self.source.state["outcome"] != "ready":
                    raise Refused("Reset the source first.")
                if op == "pulse":
                    if self.source.state["pulses"] >= 6:
                        raise Refused("Reset before the next tide.")
                    await self.source.act(op)
                else:
                    if not power_ok(body.get("power")):
                        raise Refused("Invalid power.", 400)
                    await self.source.act(op, body["power"])
            elif op == "take":
                await self.review(self.find(body.get("id")))
            elif op == "present":
                self.present(body.get("id"), body.get("view"))
            elif op == "dismiss":
                report = self.find(body.get("id"))
                if self.focus:
                    raise Refused("Close the current review before removing a run.")
                # Keep the live entry if the worker cannot discard its point.
                # Explicitly archived pairs have a separate, independent lifetime.
                await self.engine.discard(report.point)
                del self.room.reports[report.id]
            elif op == "keep" and self.engine.hardware:
                r = self.find(body.get("id"))
                if r.id != self.focus:
                    raise Refused("Open the run first.")
                if not r.kept:
                    r.kept = await library.keep(self.engine, self.room, r)
            elif op == "back":
                await self.leave_review()
            elif op == "jump":
                if not self.inspection:
                    raise Refused("Open a returned run first.")
                await self.inspection.act("jump")
            elif op in ("test", "control"):
                await self.verify(self.find(body.get("id")), clear=op == "control")
            elif op in ("release", "recover"):
                slot = body.get("seat")
                if not self.room or type(slot) is not int or slot not in range(1, SLOTS + 1):
                    raise Refused("Unknown seat.", 400)
                seat = self.room.seats[slot - 1]
                if op == "recover":
                    await self.room.recover(seat)
                    return
                p = seat.player
                if p and "name" in body and body["name"] != p.name:
                    raise Refused("That seat has changed hands.")
                if p:
                    await self.room.release(p)
            else:
                raise Refused("Unknown studio action.", 400)
        finally:
            self.busy = ""
            self.notify()

    async def maintain(self):
        while True:
            await asyncio.sleep(2)
            try:
                r = self.room
                if r and not r.preparing and not r.closed:
                    if time.monotonic() >= r.until and not self.busy:
                        await self.command(self.secret, {"op": "end"})
                    else:
                        await r.expire()
            except Exception:
                log.exception("Seat maintenance failed")
