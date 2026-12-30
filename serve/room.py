"""Admission, seats and immutable handoffs for one moment.

Membership changes happen before any await. Only the owner of a seat may
send input. A separate per-seat lock covers both replacement and reporting.
"""

import asyncio
import contextlib
import logging
import secrets
import time
from collections import deque
from dataclasses import dataclass, field

from . import (
    bundle,
    cases,
    checks,
    collection,
    games,
    history,
    library,
    lobby,
    recovery,
    results,
    sources,
    staging,
)
from .admission import MAX_QUEUE as MAX_QUEUE
from .admission import Admission, Limits, Refused, Window, new_key, secret_equal, until
from .delivery import Receipts
from .game import Frame, Game, Point, milliseconds, power_ok
from .operations import Operations
from .sizing import InsufficientCapacity
from .storage import InUse

log = logging.getLogger(__name__)
MAX_REPORTS = 6
MAX_ATTEMPTS = 12
GRACE = 45
MAX_ROOM_SECONDS = 180 * 60
MAX_TURN_SECONDS = 30 * 60
REPAIR_DELAYS = (5, 15, 45)
DEFAULT_PROMPT = "I fixed the gate. Can you still dash through it?"
ALIASES = ("Nova", "Pip", "Echo", "Sol", "Rook", "Ivy", "Finch", "Juno", "Ash", "Ori", "Jet", "Lux")


def text(value, limit):
    if not isinstance(value, str) or len(value) > limit:
        raise Refused(f"Use up to {limit} characters.", 400)
    if any(0xD800 <= ord(ch) <= 0xDFFF for ch in value):
        raise Refused("Invalid text.", 400)
    return " ".join(value.split())


def seat_channel(number):
    # Channels 4-8 belong to takeover and comparison frames.
    return number if number <= 3 else number + 5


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
class Finish:
    """A bounded read-only receipt, separate from the next player's seat."""

    game: dict
    frame: Frame


@dataclass
class Player:
    name: str
    entry: str = field(repr=False)
    identity: bytes | None = field(default=None, repr=False)
    join_id: str | None = field(default=None, repr=False)
    claimed: bool = False
    receipts: Receipts = field(default_factory=Receipts, repr=False)
    ticket: str = field(default_factory=new_key, repr=False)
    actions: Window = field(default_factory=lambda: Window(30, 5), repr=False)
    reads: Window = field(default_factory=lambda: Window(60, 5), repr=False)
    reconnects: Window = field(default_factory=lambda: Window(12, 10), repr=False)
    created: float = field(default_factory=time.monotonic)
    until: float = 0
    seated_at: float = 0
    turn_end: float = 0
    offer_until: float = 0
    seat: int = 0
    attempts: int = 0
    turn_version: int = 0
    sockets: int = 0
    seen: float = field(default_factory=time.monotonic)
    reported: str = ""
    finished: Finish | None = field(default=None, repr=False)

    def expired(self, now):
        return (not self.sockets and now - self.seen >= GRACE) or (self.seat and now >= self.until)

    def start_turn(self, now, seconds, room_end):
        self.offer_until = 0
        self.seated_at = now
        self.turn_end = now + seconds
        self.until = min(room_end, self.turn_end)


@dataclass
class Seat:
    number: int
    game: Game
    player: Player | None = None
    op: str = ""
    failures: int = 0
    retry_at: float = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def available(self):
        return not self.player and not self.op and not self.game.dead and not self.game.broken


@dataclass
class Report:
    id: str
    author: str
    note: str
    point: Point
    when: int
    route: tuple[bundle.Move, ...] = ()
    kept: int = 0
    results: dict = field(default_factory=dict)
    screens: dict[str, Frame] = field(default_factory=dict)
    final_verdict: str = ""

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
    def __init__(self, studio, point, prompt, *, private=False):
        self.studio = studio
        self.engine = studio.engine
        self.point = point
        self.prompt = prompt
        self.access = Admission(private=private)
        self.limits = studio.limits
        self.players: dict[str, Player] = {}
        self.waiting: deque[Player] = deque()
        self.seats: list[Seat] = []
        self.reports: dict[str, Report] = {}
        self.collection = collection.Collection()
        self.until = 0.0
        self.latest_end = 0.0
        self.clock_revision = 0
        self.preparing = True
        self.closed = False
        self.cleanup_after = 0.0
        self.count = 0
        self.runs = 0
        self.elapsed_ms = 0
        self.pending = 0
        self.unaccepted: list[Point] = []
        self.return_lock = asyncio.Lock()
        self.recovered = False

    @property
    def invite(self):
        return self.access.invite

    @property
    def active(self):
        return not self.closed and not self.preparing and time.monotonic() < self.until

    def notify(self):
        self.studio.notify()

    def hide_card(self):
        self.studio.card.hide()

    async def prepare(self):
        t = time.monotonic()
        # The worker serializes mutations. Make readiness and resource cost explicit.
        if self.engine.hardware:
            await self.engine.check_room(self.limits.seats)
        for n in range(1, self.limits.seats + 1):
            replica = await self.engine.restore(self.point)
            replica.changed = self.notify
            self.seats.append(Seat(n, replica))
            self.notify()
        if self.studio.journal and not self.recovered:
            await self.studio.journal.write(self, ())
        self.elapsed_ms = milliseconds(t)
        opened = time.monotonic()
        self.until = opened + self.studio.lifetime
        self.latest_end = opened + MAX_ROOM_SECONDS
        self.preparing = False
        self.notify()

    def admit(self, invite, existing, *, address=None, budget=None, join_id=None):
        if not self.active:
            raise Refused("This moment has closed. Ask the creator for a new link.", 410)
        if self.studio.busy == "end":
            raise Refused("The creator is finishing this playtest.", 409)
        if existing is not None:
            # A consumed pass or rotated public link can still resume exactly
            # the ticket it issued. A stale ticket never joins as a new player.
            p = self.players.get(existing) if isinstance(existing, str) else None
            if not p or not secret_equal(invite, p.entry) or p.expired(time.monotonic()):
                raise Refused("Your previous turn has ended. Open a fresh play link.", 410)
            p.reconnects.check()
            return p
        if join_id:
            # Only replay an unanswered admission. After the first authenticated
            # request, resumption requires the actual seat credential.
            for p in self.players.values():
                if secret_equal(join_id, p.join_id) and secret_equal(invite, p.entry):
                    if p.claimed or p.expired(time.monotonic()):
                        raise Refused("Your previous turn has already been claimed.", 410)
                    p.reconnects.check()
                    return p
        self.access.validate(invite)
        if self.studio.ops.reason:
            raise Refused("The room is temporarily unavailable. Try again shortly.", 503, retry_after=10)
        if budget:
            budget.check()
        identity = None
        if self.limits.per_ip and address is not None:
            identity = self.access.identity(address)
            if (
                sum(p.identity == identity and not p.finished for p in self.players.values())
                >= self.limits.per_ip
            ):
                raise Refused("This network has reached its player limit. Try again later.", 429)
        vacant = any(s.available for s in self.seats)
        if len(self.waiting) >= self.limits.queue and not vacant:
            raise Refused("The queue is full. Try the same link a little later.", 429, retry_after=10)
        name = ALIASES[self.count % len(ALIASES)]
        if self.count >= len(ALIASES):
            name += f" {self.count // len(ALIASES) + 1}"
        player = Player(name, invite, identity, join_id)
        self.access.passes.pop(invite, None)
        self.players[player.ticket] = player
        self.waiting.append(player)
        self.count += 1
        self.assign(arriving=player)
        return player

    def assign(self, *, arriving=None):
        for p in list(self.waiting):
            if p.expired(time.monotonic()):
                self.waiting.remove(p)
                del self.players[p.ticket]
        for seat in self.seats:
            if self.closed or not self.waiting or time.monotonic() >= self.until:
                break
            if seat.available:
                p = self.waiting.popleft()
                p.seat = seat.number
                now = time.monotonic()
                if self.limits.ready and p is not arriving:
                    # Reserve the untouched game. A heartbeat or a reconnect is
                    # not consent to start a full turn in a background tab.
                    p.offer_until = now + self.limits.ready
                    p.until = min(self.until, p.offer_until)
                else:
                    p.start_turn(now, self.limits.turn, self.until)
                seat.player = p
        self.notify()

    def extend(self, body):
        """Extend a live deadline without reviving a ticket or lengthening a pass."""
        now = time.monotonic()
        if (
            not self.active
            or body.get("room") != self.access.id
            or type(body.get("revision")) is not int
            or body["revision"] != self.clock_revision
        ):
            raise Refused("The room or its timers changed. Check the current time left.")
        if body.get("target") == "room":
            if self.until >= self.latest_end:
                raise Refused("This room has reached its three-hour limit.")
            self.until = min(self.latest_end, self.until + 600)
            for seat in self.seats:
                p = seat.player
                if p and not p.reported and not p.expired(now):
                    p.until = min(self.until, p.offer_until or p.turn_end)
        elif body.get("target") == "turn":
            slot = body.get("seat")
            if type(slot) is not int or not 1 <= slot <= len(self.seats):
                raise Refused("Choose an occupied seat.", 400)
            p = self.seats[slot - 1].player
            if not p or body.get("name") != p.name or p.expired(now) or p.reported:
                raise Refused("This player's turn has ended.")
            if p.offer_until:
                raise Refused("This player has not started their turn yet.")
            if p.until >= self.until or p.turn_end >= p.seated_at + MAX_TURN_SECONDS:
                raise Refused("The turn is at the room or player time limit.")
            p.turn_end = min(p.turn_end + 120, p.seated_at + MAX_TURN_SECONDS)
            p.until = min(p.turn_end, self.until)
        else:
            raise Refused("Choose a room or a turn.", 400)
        self.clock_revision += 1
        self.notify()

    async def refresh(self, seat, *, undo=False):
        prior = seat.game
        # A departed player's VM can release its resources before replacement.
        # A player retrying their own move keeps the previous game on failure.
        if not seat.player:
            await prior.close()
        game = await self.engine.undo_move(prior) if undo else await self.engine.restore(self.point)
        game.changed = self.notify
        seat.game = game
        if not prior.dead:
            await prior.retire()

    async def replenish(self, seat):
        """Replace a vacated game under the seat lock. Only a verified game can rejoin the queue."""
        seat.op = "restoring"
        self.notify()
        try:
            await self.refresh(seat)
        except BaseException:
            self.unavailable(seat)
            raise
        seat.op = ""
        seat.retry_at = 0
        seat.failures = 0
        self.assign()

    def unavailable(self, seat):
        seat.op = "offline"
        seat.failures += 1
        seat.retry_at = (
            time.monotonic() + REPAIR_DELAYS[seat.failures - 1]
            if seat.failures <= len(REPAIR_DELAYS)
            else 0
        )
        self.studio.ops.event("seat offline")
        self.notify()

    async def recover(self, seat):
        async with seat.lock:
            if self.closed or time.monotonic() >= self.until or seat.player or seat.op != "offline":
                raise Refused("Only an unavailable seat can be restored.")
            try:
                await self.replenish(seat)
            except Exception:
                self.studio.ops.repairs.labels("failed").inc()
                raise
            self.studio.ops.repairs.labels("ok").inc()
            self.studio.ops.event("seat restored")

    async def repair(self):
        for seat in self.seats:
            if seat.player or seat.lock.locked() or not self.active:
                continue
            if not seat.op and (seat.game.dead or seat.game.broken):
                self.unavailable(seat)
            if (
                seat.op == "offline"
                and seat.retry_at
                and time.monotonic() >= seat.retry_at
                and self.studio.ops.reachable
                and not self.studio.ops.pressure
                and not self.studio.ops.draining
            ):
                try:
                    await self.recover(seat)
                except Exception:
                    log.warning("Seat %d still unavailable", seat.number)

    async def release(self, p: Player, *, only_expired=False, receipt=False, expected_turn=None):
        if self.closed or self.players.get(p.ticket) is not p:
            return
        if p.finished:
            # The old seat may be locked by an entirely different player.
            if not receipt and (not only_expired or p.expired(time.monotonic())):
                del self.players[p.ticket]
                self.notify()
            return
        if not p.seat:
            self.waiting.remove(p)
            del self.players[p.ticket]
            self.notify()
            return
        seat = self.seats[p.seat - 1]
        async with seat.lock:
            if self.closed or self.players.get(p.ticket) is not p:
                return
            if only_expired and not p.expired(time.monotonic()):
                return
            if p.finished:
                if not receipt:
                    del self.players[p.ticket]
                    self.notify()
                return
            if seat.player is not p:
                return
            if expected_turn is not None and expected_turn != p.turn_version:
                raise Refused("Your run changed. Check the game before leaving.")
            if receipt:
                if (
                    not p.reported
                    or not self.waiting
                    or sum(bool(v.finished) for v in self.players.values()) >= MAX_REPORTS
                ):
                    return
                # Keep the exact returned image for retries and reconnects. It
                # must never follow the seat number into the next player's game.
                p.finished = Finish(seat.game.public(), seat.game.frame)
                self.studio.ops.event("returned seat released")
            else:
                del self.players[p.ticket]
                if p.offer_until:
                    self.studio.ops.offers.labels("expired" if only_expired else "released").inc()
            seat.player = None
            if seat.game.dead or seat.game.broken or seat.game.state["outcome"] != "ready" or p.attempts:
                if not self.active or self.studio.ops.draining:
                    self.notify()
                    return
                if not self.studio.ops.reachable or self.studio.ops.pressure:
                    self.unavailable(seat)
                    return
                await self.replenish(seat)
            else:
                self.assign()

    async def action(self, p, op, request):
        if self.closed or time.monotonic() >= self.until or self.players.get(p.ticket) is not p:
            raise Refused("This seat is closed.", 410)
        if op == "leave":
            if "version" in request and type(request["version"]) is not int:
                raise Refused("Choose the current turn.", 400)
            await self.release(p, expected_turn=request.get("version"))
            return
        if p.finished:
            raise Refused("This run has already been returned.")
        if not p.seat:
            raise Refused("Waiting for a seat.")
        seat = self.seats[p.seat - 1]
        if seat.player is not p or time.monotonic() >= p.until:
            raise Refused("This seat has expired.", 410)
        if seat.lock.locked() or seat.op:
            raise Refused("Your last move is still in progress.")
        if p.offer_until:
            if op != "start-turn":
                raise Refused("Start your turn before playing.")
            now = time.monotonic()
            if now >= p.until:
                raise Refused("This seat offer has expired.", 410)
            p.start_turn(now, self.limits.turn, self.until)
            self.studio.ops.offers.labels("accepted").inc()
            self.notify()
            return
        if op == "start-turn":
            raise Refused("This turn has already started.")
        if p.reported:
            raise Refused("This run has already been returned.")
        pack = self.engine.bundle
        exploring = getattr(self.engine, "fresh_boards", False)
        if op not in ("move" if pack else "dash", "retry", "report") and not (op == "undo" and exploring):
            raise Refused("Unknown player action.", 400)
        async with seat.lock:
            game = seat.game
            if "version" in request and (
                type(request["version"]) is not int or request["version"] != p.turn_version
            ):
                raise Refused("Your game changed. Check the current run before trying again.")
            ready = not game.broken and game.state["outcome"] == "ready"
            if game.broken and op != "retry":
                raise Refused("The last input could not be confirmed. Try again from the shared start.")
            if op == "dash" and (not ready or not power_ok(request.get("power"))):
                raise Refused("Choose a power from 10 to 100 in steps of 5.", 400)
            moved = game.state["tick"] - self.point.state["tick"]
            limit = bundle.MAX_PLAY if pack else MAX_ATTEMPTS
            if pack and op == "move":
                move = pack.read_move(request, game.state.get("window_size", bundle.MONITOR))
                if move is None:
                    raise Refused("Choose a valid game input.", 400)
                if not ready or moved >= bundle.MAX_PATH or p.attempts >= limit:
                    raise Refused("This route has finished.")
            if pack and op in ("report", "retry", "undo") and not moved and not game.broken:
                raise Refused("Play a move first.")
            if not pack and op != "dash" and ready:
                raise Refused("Play a dash first.")
            if op in ("retry", "undo") and p.attempts >= limit:
                raise Refused("Attempt limit reached. Send this run or free the seat.")
            seat.op = op
            self.notify()
            try:
                if op in ("dash", "move"):
                    p.turn_version += 1
                    p.attempts += 1
                    await game.act(op, move if pack else request["power"])
                    if not moved:
                        self.runs += 1
                elif op in ("retry", "undo"):
                    await self.refresh(seat, undo=op == "undo")
                    p.turn_version += 1
                else:
                    await self.report(p, game, text(request.get("note", ""), 240))
            finally:
                seat.op = ""
                self.notify()

    async def report(self, p, game, note):
        if self.studio.busy == "end":
            raise Refused("The creator is finishing this playtest.", 409)
        if len(self.unaccepted) >= MAX_REPORTS:
            raise Refused("The studio needs to check recovery storage before accepting another run.", 503)
        if len(self.reports) + self.pending >= MAX_REPORTS:
            raise Refused("The creator's report shelf is full.")
        self.pending += 1
        try:
            handoff = await game.capture()
            report = Report(secrets.token_hex(5), p.name, note, handoff, int(time.time() * 1000))
            if self.engine.bundle:
                report.route = tuple(value for _, value in handoff.commands[len(self.point.commands) :])
            async with self.return_lock:
                if self.active and self.studio.journal:
                    try:
                        await self.studio.journal.write(self, [*self.reports.values(), report])
                    except (recovery.UncertainWrite, asyncio.CancelledError):
                        self.unaccepted.append(handoff)
                        self.studio.ops.event("recovery write uncertain")
                        raise
                    except Exception:
                        await self.engine.retired.abandon(handoff.name, checkpoint=True)
                        raise
                if not self.active:
                    # Closing revokes tickets before it waits for this lock. If it
                    # raced the journal write, clear the journal before deleting
                    # anything it could reference. close() also waits for our seat.
                    self.unaccepted.append(handoff)
                    raise Refused("This playtest ended before the return could be accepted.", 410)
                self.reports[report.id] = report
                p.reported = report.id
                p.until = min(p.until, time.monotonic() + GRACE)
        finally:
            self.pending -= 1

    async def collect(self, body):
        """Persist the exact set the operator confirmed before releasing its playable copies."""
        if self.studio.focus or self.studio.inspection:
            raise Refused("Close the current review before clearing returns.")
        async with self.return_lock:
            data = results.capture(self, body)
            batch = list(self.reports.values())
            key = await collection.persist(data)
            if not self.active:
                raise Refused("Results saved. The room has closed.", 410)
            if self.studio.journal:
                try:
                    await self.studio.journal.write(self, ())
                except (OSError, ValueError) as exc:
                    raise Refused(
                        "Results saved. Check recovery storage before clearing returns.", 503
                    ) from exc
            # A submission can capture while we write. Its final publication
            # waits for this lock, so it will be part of the next batch.
            self.reports.clear()
            self.collection.saved(len(batch))
            self.notify()
        await asyncio.gather(
            *(self.engine.retired.abandon(report.point.name, checkpoint=True) for report in batch)
        )
        return {"id": key, "cleared": len(batch)}

    async def dismiss(self, report):
        # Remove the reference before discarding the checkpoint. Recovery
        # can safely ignore an extra point, never a missing one.
        async with self.return_lock:
            journal = self.studio.journal
            if journal:
                await journal.write(self, [r for r in self.reports.values() if r is not report])
                # The journal has committed the removal. A lost DELETE response
                # cannot safely be rolled back to a potentially missing point.
                del self.reports[report.id]
                await self.engine.retired.abandon(report.point.name, checkpoint=True)
            else:
                await self.engine.discard(report.point)
                del self.reports[report.id]

    async def expire(self):
        before = len(self.access.passes)
        self.access.expire()
        if len(self.access.passes) != before:
            self.notify()
        failure = None
        for p in list(self.players.values()):
            try:
                if p.expired(time.monotonic()):
                    await self.release(p, only_expired=True)
                elif self.waiting and p.reported and not p.finished:
                    await self.release(p, receipt=True)
            except Exception as exc:
                # The individual seat has its own repair state. Keep the rest of the queue moving.
                failure = failure or exc
        if failure:
            raise failure

    def view(self, p: Player | None):
        info = {
            "prompt": self.prompt,
            "queued": len(self.waiting),
            "runs": self.runs,
            "returns_full": len(self.reports) + self.pending >= MAX_REPORTS,
            "expires": until(self.until) if self.until else None,
            "tick": self.point.state["tick"],
            "preparing": self.preparing,
            "turn_seconds": self.limits.turn,
            "ready_seconds": self.limits.ready,
            "clock_revision": self.clock_revision,
        }
        if p:
            info.update(
                player=p.name,
                seat=p.seat,
                attempts=p.attempts,
                turn_version=p.turn_version,
                limit=bundle.MAX_PLAY if self.engine.bundle else MAX_ATTEMPTS,
                reported=bool(p.reported),
                offered=bool(p.offer_until),
                position=0 if p.seat else list(self.waiting).index(p) + 1,
                deadline=until(p.until) if p.until else None,
            )
            if p.finished:
                info.update(game=p.finished.game, op="")
            elif p.seat and not p.offer_until:
                s = self.seats[p.seat - 1]
                info.update(game=s.game.public(), op=s.op)
            elif not p.seat:
                occupied = [s.player.until for s in self.seats if s.player]
                info["next_turn"] = until(min(occupied)) if len(occupied) == self.limits.seats else None
            return info
        seats = [
            {
                "number": s.number,
                "channel": seat_channel(s.number),
                "name": s.player.name if s.player else None,
                "connected": bool(s.player and s.player.sockets),
                "retry_at": until(s.retry_at) if s.retry_at else None,
                "deadline": until(s.player.until) if s.player else None,
                "op": s.op,
                "attempts": s.player.attempts if s.player else 0,
                "reported": bool(s.player and s.player.reported),
                "offered": bool(s.player and s.player.offer_until),
                "can_extend": bool(
                    s.player
                    and not s.player.reported
                    and not s.player.offer_until
                    and s.player.until < self.until
                    and s.player.turn_end < s.player.seated_at + MAX_TURN_SECONDS
                ),
                "game": s.game.public(),
                "ready_ms": s.game.ready_ms,
                "machine": s.game.name,
            }
            for s in self.seats
        ]
        return info | {
            "active": self.active,
            "can_extend": self.active and self.until < self.latest_end,
            "closing": self.closed and not self.studio.archived,
            "recovered": self.recovered,
            "card_until": until(self.studio.card.deadline)
            if self.studio.card.active and not self.studio.card.lobby
            else None,
            "invite": self.invite if self.active and not self.access.private else "",
            "access": self.access.view(),
            "waiting": [{"name": p.name, "connected": bool(p.sockets)} for p in self.waiting],
            "queue_limit": self.limits.queue,
            "seats": seats,
            "reports": [r.view() for r in reversed(list(self.reports.values()))],
            "start": point_info(self.point),
            "warm_ms": self.elapsed_ms,
            "joined": self.count,
            "pending": self.pending,
            "collection": self.collection.view(),
        }

    async def close(self):
        self.closed = True
        self.hide_card()
        self.notify()
        if self.studio.journal:
            async with self.return_lock:
                self.studio.journal.clear()
        for seat in self.seats:
            async with seat.lock:
                await seat.game.close()
                seat.player = None
        for report in self.reports.values():
            await self.engine.discard(report.point)
        for point in self.unaccepted:
            await self.engine.discard(point)
        self.unaccepted.clear()
        await self.engine.discard(self.point)
        self.players.clear()
        self.waiting.clear()


class Studio:
    def __init__(
        self,
        engine,
        *,
        lifetime=2700,
        limits=None,
        audience="",
        recovery_port=None,
        catalogue=None,
        build_store=None,
        lobby_file=None,
    ):
        self.engine = engine
        self.games = catalogue
        self.build_store = build_store
        self.check_run = None
        self.bundle = engine.bundle
        self.lifetime = lifetime
        self.limits = limits or Limits()
        self.audience = audience
        self.ops = Operations(self)
        self.journal = recovery.Journal(engine.recovery_file, recovery_port) if recovery_port else None
        self.discard_on_exit = False
        self.instance = secrets.token_hex(12)  # Public, rotates per process and grants no access.
        self.secret = new_key()
        self.receipts = Receipts()
        self.wall_key = new_key()
        self.card = lobby.InvitationCard(self.notify)
        self.lobby_file = lobby_file
        self.lobby = lobby_file.restore() if lobby_file else None
        self.room: Room | None = None
        self.source: Game | None = None
        self.source_version = 0
        self.previous: Point | None = None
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
        self.saved_session: Studio | None = None
        self._saved_scope = contextlib.AsyncExitStack()

    def notify(self):
        for event in self.events:
            event.set()

    async def boot(self, saved=None, resume=None, *, monitor=False):
        self.stage = "boot"
        self.error = ""
        self.notify()
        try:
            if resume:
                await self.resume_room(resume)
            elif saved:
                await self.reopen(saved)
            else:
                self.source = await self.engine.start()
                if self.games and self.source.build != self.games.default:
                    raise RuntimeError("The configured game changed during startup.")
                self.source.changed = self.notify
                self.stage = "capture"
                self.notify()
                self.begin = await self.source.capture()
            if monitor:
                # The listeners are already serving the loading screen. During
                # the first inventory read the worker has no health sample yet.
                self.stage = "checking"
                self.notify()
                await self.ops.probe()
                if self.ops.draining:
                    return
            self.stage = "ready"
            if monitor and (issue := self.ops.startup_issue):
                raise RuntimeError("Studio readiness check failed. " + issue)
            self.ops.event("ready")
        except Exception:
            log.exception("Startup failed")
            self.stage = "error"
            self.error = "Could not start the game. Check the server log and run the setup check."
            raise
        finally:
            self.notify()

    def finish(self):
        self.card.hide()
        if self.journal and self.discard_on_exit:
            self.journal.clear()
        if (
            not self.journal
            and self.room
            and not self.room.closed
            and self.room.collection.enabled
            and self.room.reports
        ):
            # Listeners have drained. A plain SIGTERM has no caller to receive
            # a save failure. Protected sessions keep their journal instead.
            try:
                results.save_verified(
                    results.capture(self.room, collection.selection(self.room), final=True)
                )
            except (ValueError, OSError, Refused, RuntimeError):
                log.error("Could not save the last batch on shutdown. No recovery journal is enabled.")

    async def resume_room(self, snapshot):
        if not self.journal or self.journal.path != snapshot.path:
            raise RuntimeError("Recovery file does not belong to this studio")
        self.stage = "recovering"
        self.notify()
        meta = snapshot.meta

        def point(item):
            return library.point_from(item, item["name"])

        self.begin = point(meta["begin"])
        shared = point(meta["point"])
        self.source = await self.engine.restore(shared)
        self.source.changed = self.notify
        room = self.room = Room(self, shared, meta["prompt"], private=True)
        room.access.paused = True
        room.recovered = True
        room.collection.enabled = meta.get("auto_collect", False)
        room.count, room.runs = meta["joined"], meta["runs"]
        for data in meta["reports"]:
            returned = point(data["point"])
            report = Report(data["id"], data["author"], data["note"], returned, data["when"])
            if snapshot.final:
                report.final_verdict = data["verification"]
            if self.bundle:
                report.route = tuple(v for _, v in returned.commands[len(shared.commands) :])
            with contextlib.suppress(ValueError, OSError):
                report.kept = library.Archive.read(report.id).meta["bytes"]
            room.reports[report.id] = report
        if snapshot.final:
            # A pending final write is a private recovery operation. There
            # is no admission window, timer reset or pool of viewer guests.
            room.preparing = False
            room.collection.holding = room.collection.final_recorded = True
            room.collection.retry_at = time.monotonic()
            self.ops.event("recovered expired room")
            self.notify()
            return
        # A failure here keeps the original protected points for another attempt.
        await room.prepare()
        log.info("Recovered %d reports at tick %s. Joins paused.", len(room.reports), shared.state["tick"])

    async def reopen(self, saved):
        if saved.start_only:
            raise Refused("Use this starting position as a source in the matching game.")
        self.archived = True
        self.stage = "reopen"
        self.notify()
        meta = saved.meta
        await asyncio.to_thread(saved.verify)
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

    async def open_saved(self, key):
        """A private review has its own worker lease. OBS stays on the live game."""
        from .virtax import Virtax

        if self.room:
            raise Refused("End the current room before opening a saved review.")
        async with contextlib.AsyncExitStack() as scope:
            try:
                saved = scope.enter_context(library.open_saved(key))
                if saved.start_only:
                    raise Refused("Use this starting position as a source in the matching game.")
                engine = await scope.enter_async_context(
                    Virtax(self.engine.home, bundle=saved.bundle(), restore_only=True)
                )
                await scope.enter_async_context(engine.retired.monitor())
                review = Studio(engine)
                review.events = self.events
                await review.boot(saved)
            except ValueError as exc:
                raise Refused(
                    "Could not verify this saved run. Check its files or use ./ptm verify."
                ) from exc
            self._saved_scope = scope.pop_all()
            # The browser uses a single sequence across the live and archived
            # studio. Two distinct games can have identical first pictures.
            review.source_version = self.source_version + 1
            self.saved_session = review
            self.notify()

    async def close_saved(self):
        if not self.saved_session:
            return  # Also registered as a shutdown callback on every studio.
        try:
            await self._saved_scope.aclose()
        finally:
            self.source_version = self.saved_session.source_version + 1
            self.saved_session = None
            self.notify()

    def authorize(self, ticket):
        if secret_equal(ticket, self.secret):
            return None  # Only an exact creator credential can select this role.
        if self.room and not self.room.closed and isinstance(ticket, str):
            p = self.room.players.get(ticket)
            if p and (not self.room.active or p.expired(time.monotonic())):
                raise Refused("This seat has expired.", 410)
            if p:
                return p
        raise Refused("This session is no longer active.", 401)

    def rekey(self, scope, publish_key):
        """Retire leaked links atomically on the event loop. Keep live player tickets."""
        if scope not in ("wall", "all") or (self.archived and scope == "wall"):
            raise Refused("Choose wall or all for an active studio.", 400)
        wall = new_key()
        if scope == "all":
            creator = new_key()
            # Retire the durable waiting link before publishing a successful
            # reset. A crash between these steps must not revive an old link.
            if self.lobby_file:
                self.lobby_file.remove()
                self.notify()
            # If the file cannot be replaced the existing key must still work.
            publish_key(creator)
            self.secret = creator
            self.receipts = Receipts()
            self.lobby = None
            if self.room and not self.archived:
                access = self.room.access
                access.change({"action": "rotate", "room": access.id}, self.room.until)
                access.paused = True
        self.wall_key = wall
        self.ops.stream_views.clear()
        self.presenting = ""
        self.card.hide()
        self.ops.event("studio links changed" if scope == "all" else "stream link changed")
        self.notify()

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
        card = self.card
        if card.active and card.lobby and not r:
            data["card"] = {"qr": card.qr, "until": until(card.deadline), "lobby": True, "waiting": True}
            del data["source"]
            return data, frames
        if r and r.active:
            if card.active:
                data["card"] = {
                    "qr": card.qr,
                    "until": until(card.deadline),
                    "lobby": card.lobby,
                    "prompt": r.prompt,
                    "playing": sum(s.player is not None for s in r.seats),
                    "seats": r.limits.seats,
                    "queued": len(r.waiting),
                    "tick": r.point.state["tick"],
                }
                del data["source"]
                return data, {0: r.point.first}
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
                        "channel": seat_channel(seat.number),
                        "name": seat.player.name if seat.player else None,
                        "game": seat.game.public(),
                        "op": "offered" if seat.player and seat.player.offer_until else seat.op,
                    }
                    for seat in r.seats
                ],
            }
            frames.update({seat_channel(seat.number): seat.game.frame for seat in r.seats})
        return data, frames

    def view(self, player):
        if player is None and self.saved_session:
            data, frames = self.saved_session.view(None)
            data["return_to_studio"] = True
            data["busy"] = self.busy or data["busy"]
            return data, frames
        data = {
            "role": "player" if player else "creator",
            "game": self.bundle.public() if self.bundle else None,
            "hardware": self.engine.hardware,
            "engine": self.engine.label,
            "stage": self.stage,
            "error": self.error,
            "room": self.room.view(player) if self.room else None,
        }
        if data["game"] and getattr(self.engine, "fresh_boards", False):
            data["game"]["explore"] = True
            if not player:
                data["can_undo"] = self.engine.can_undo(self.inspection or self.source)
        frames = {}
        if player:
            if player.finished:
                frames[0] = player.finished.frame
            elif player.seat and not player.offer_until:
                frames[0] = self.room.seats[player.seat - 1].game.frame
            else:
                frames[0] = self.room.point.first
        else:
            data.update(
                busy=self.busy,
                focus="" if self.room and self.room.closed and not self.archived else self.focus,
                presenting=self.presenting,
                capacity=self.limits.seats,
                queue_limit=self.limits.queue,
                turn_seconds=self.limits.turn,
                inspection=None,
                source=None,
                source_version=self.source_version,
                start_options=sources.start_options(self),
                previous={"tick": self.previous.state["tick"], "frame": self.previous.first.sha}
                if self.previous
                else None,
                use_view=sources.available(self),
                archived=self.archived,
                recoverable=self.journal is not None,
                warning=(self.ops.reason or self.ops.sizing_warning) if self.stage == "ready" else "",
                storage_warnings=self.ops.storage_warnings,
            )
            if self.source and self.source.state:
                s = self.source
                if self.games and not self.archived:
                    data["selected"] = s.build
                    if not self.room:
                        data["games"] = self.games.choices()
                if self.check_run and not self.room and not self.archived:
                    data["check_run"] = self.check_run
                data["source"] = s.public() | {
                    "name": s.name,
                    "renderer": s.state["renderer"],
                    "process": s.state["nonce"],
                    "boot_ms": s.ready_ms,
                }
                frames[0] = s.frame
            if self.room:
                for seat in self.room.seats:
                    frames[seat_channel(seat.number)] = seat.game.frame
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
            self.source_version += 1
        self.inspection = None
        self.focus = ""

    async def end(self):
        # Revoke credentials before waiting on a review VM or any other
        # remote cleanup. Every worker removal is safe to retry.
        self.presenting = ""
        try:
            if self.room:
                await self.room.close()
            await self.leave_review()
            if self.room:
                self.source_version += 1
            self.room = None
        except Exception as exc:
            if not self.room or not self.room.closed:
                raise
            self.room.cleanup_after = time.monotonic() + 10
            self.ops.event("cleanup pending")
            raise Refused("Room closed. The studio will retry worker cleanup.", 503) from exc
        finally:
            self.notify()

    async def share(self, prompt, *, private=False):
        if type(private) is not bool:
            raise Refused("Choose a valid sharing mode.", 400)
        if self.room or self.source.state["outcome"] != "ready":
            raise Refused("Start from an open runway with no live room.")
        self.card.hide()
        point = await self.source.capture()
        self.room = Room(
            self,
            point,
            prompt or (self.bundle.challenge if self.bundle else DEFAULT_PROMPT),
            private=private,
        )
        self.source_version += 1
        self.notify()
        try:
            await self.room.prepare()
        except InsufficientCapacity as exc:
            await self.end()
            raise Refused(str(exc), 503) from exc
        except BaseException:
            await self.end()
            raise

    async def review(self, report):
        self.room.hide_card()
        await self.leave_review()
        self.focus = report.id
        self.source_version += 1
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
        if self.saved_session and op != "close-save":
            if self.busy:
                raise Refused("The studio is busy.")
            return await self.saved_session.command(self.saved_session.secret, body)
        # Local one-shot clients can omit this precondition. Browser actions
        # must still target the game or takeover that was on screen at send.
        if "version" in body and op in (
            "share",
            "reset",
            "pulse",
            "dash",
            "move",
            "undo",
            "jump",
            "take",
            "back",
            "test",
            "control",
            "keep",
            "present",
            "open-save",
            "close-save",
        ):
            active = self.saved_session or self
            if type(body["version"]) is not int or body["version"] != active.source_version:
                raise Refused("The source changed. Check the current game.")
        if op == "stop-tests":
            return checks.stop(self, body)
        if op == "lobby":
            return lobby.control(self, body)
        if op == "extend":
            if not self.room or self.archived or self.busy == "end":
                raise Refused("Open a live room first.")
            return self.room.extend(body)
        if op == "card":
            if (
                not self.room
                or self.room.access.id != body.get("room")
                or type(body.get("show")) is not bool
            ):
                raise Refused("Open the current room's play link first.")
            if body["show"]:
                if self.busy or not secret_equal(body.get("invite"), self.room.invite):
                    raise Refused("The link changed or the studio is busy.")
                self.card.show(self)
            else:
                self.room.hide_card()
            return
        if op == "access":
            if not self.room or not self.room.active or self.busy == "end":
                raise Refused("Open a live room first.")
            result = self.room.access.change(body, self.room.until)
            if body.get("action") in ("rotate", "pause", "public", "private"):
                self.room.hide_card()
            self.notify()
            return result
        if op == "present" and body.get("view") == "":
            # An operator can cut back to the grid even during a slow replay.
            self.present(body.get("id"), "")
            return
        if self.stage != "ready" or self.busy:
            raise Refused("The studio is busy.")
        if (
            op in ("end", "release", "recover")
            and "room" in body
            and (not self.room or body["room"] != self.room.access.id)
        ):
            raise Refused("The playtest has changed. Check the current room.")
        if self.room and self.room.closed and not self.archived and op != "end":
            raise Refused("The room is waiting for worker cleanup.")
        if self.room and self.room.collection.holding and op not in ("end", "forget-results"):
            raise Refused("Finish saving the expired room first.")
        if self.saved_session and self.saved_session.busy:
            raise Refused("Finish the saved review operation first.")
        if self.archived and op not in ("test", "control", "move", "jump", "take"):
            raise Refused("This is a private saved review.")
        if op in (
            "open-save",
            "switch-game",
            "new-board",
            "apply-build",
            "use-save",
            "use-view",
            "undo-source",
        ):
            self.card.hide()
        self.busy = op
        self.notify()
        try:
            if self.bundle and op in ("dash", "pulse", "jump", "control"):
                raise Refused("Unsupported action for this game.", 400)
            if (
                op in ("open-save", "close-save", "classify", "verify-save", "forget-save")
                and self.engine.hardware
            ):
                if op == "open-save":
                    await self.open_saved(body.get("id"))
                elif op == "close-save":
                    await self.close_saved()
                else:
                    await asyncio.to_thread(library.manage, op, body)
                    if op == "forget-save" and self.room and body["id"] in self.room.reports:
                        self.room.reports[body["id"]].kept = 0
            elif op == "run-tests":
                return await checks.run(self, body)
            elif op == "save-check":
                run = self.check_run
                if not run or run["id"] != body.get("id"):
                    raise Refused("This test run is no longer available.")
                try:
                    return {"id": await asyncio.to_thread(history.save, run)}
                except (ValueError, OSError) as exc:
                    raise Refused(
                        "Could not verify the report. Download JUnit before starting another run.", 503
                    ) from exc
            elif op == "forget-check":
                try:
                    await asyncio.to_thread(history.forget, body.get("id"), body.get("confirm"))
                except (ValueError, OSError) as exc:
                    raise Refused("This saved test report is unavailable.", 404) from exc
            elif op in ("switch-game", "new-board"):
                await games.switch(self, body)
            elif op == "apply-build":
                return await staging.apply(self, body)
            elif op == "save-start":
                return await sources.keep_start(self, body)
            elif op in ("use-view", "use-save", "undo-source"):
                await sources.apply(self, body)
            elif op == "auto-results":
                await collection.configure(self.room, body)
            elif op == "collect-results":
                if not self.room:
                    raise Refused("Choose a live playtest first.")
                return await self.room.collect(body)
            elif op == "save-results":
                data = results.capture(self.room, body)
                try:
                    return {"id": await asyncio.to_thread(results.save, data)}
                except (ValueError, OSError) as exc:
                    raise Refused(
                        "Could not save the results. Check storage and file integrity.", 503
                    ) from exc
            elif op == "forget-results":
                try:
                    await asyncio.to_thread(results.forget, body.get("id"), body.get("confirm"))
                    if self.check_run and body.get("id") in self.check_run["result_id"].split(","):
                        self.check_run = None
                except (ValueError, OSError) as exc:
                    raise Refused("This result set is missing or damaged.", 409) from exc
            elif op == "share":
                publish = "list_in" in body
                first_pass = body.get("first_pass", False)
                if type(first_pass) is not bool or (first_pass and body.get("private") is not True):
                    raise Refused("A first pass requires a private room.", 400)
                if publish and (
                    not self.lobby
                    or body["list_in"] != self.lobby.id
                    or body.get("private", False) is not False
                    or self.ops.reason
                ):
                    raise Refused("Choose the current lobby and a public starting position.")
                await self.share(text(body.get("prompt", ""), 112), private=body.get("private", False))
                if first_pass:
                    # Issue the pass under the same creator operation as the capture.
                    # A delayed client must never mint a pass for a replacement room.
                    room = self.room
                    return room.access.change({"room": room.access.id, "action": "pass"}, room.until)
                if publish:
                    # Warming the copies may take seconds. The operator can
                    # still revoke or replace a lobby during that interval.
                    try:
                        lobby.control(
                            self,
                            {
                                "action": "list",
                                "lobby": body["list_in"],
                                "room": self.room.access.id,
                                "invite": self.room.invite,
                            },
                        )
                    except Refused as exc:
                        raise Refused(
                            "The room is ready but stayed hidden. Check the lobby before listing it."
                        ) from exc
                    return {"listed_room": self.room.access.id}
            elif op == "undo" and getattr(self.engine, "fresh_boards", False):
                game = self.inspection or self.source
                if not self.engine.can_undo(game):
                    raise Refused("No move to undo in this copy.")
                restored = await self.engine.undo_move(game)
                restored.changed = self.notify
                if self.inspection:
                    self.inspection = restored
                else:
                    self.source = restored
                self.source_version += 1
                await game.retire()
            elif op == "move" and self.bundle:
                game = self.inspection or self.source
                limit = (
                    self.find(self.focus).point.state["tick"] + bundle.MAX_REVIEW
                    if self.inspection
                    else bundle.MAX_SOURCE
                )
                move = self.bundle.read_move(body, game.state.get("window_size", bundle.MONITOR))
                if move is None:
                    raise Refused("Choose a valid game input.", 400)
                if game.state["tick"] >= limit or game.state["outcome"] != "ready":
                    raise Refused("This route has finished.")
                self.source_version += 1
                await game.act("move", move)
            elif op == "end":
                saved = await collection.before_end(self, body)
                await self.end()
                return saved
            elif op == "reset":
                game = await self.engine.restore(self.begin)
                game.changed = self.notify
                prior, self.source = self.source, game
                self.source_version += 1
                saved, self.previous = self.previous, None
                await prior.retire()
                if saved:
                    await self.engine.retired.abandon(saved.name, checkpoint=True)
            elif op in ("pulse", "dash"):
                if self.source.state["outcome"] != "ready":
                    raise Refused("Reset the source first.")
                if op == "pulse":
                    if self.source.state["pulses"] >= 6:
                        raise Refused("Reset before the next tide.")
                    self.source_version += 1
                    await self.source.act(op)
                else:
                    if not power_ok(body.get("power")):
                        raise Refused("Invalid power.", 400)
                    self.source_version += 1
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
                await self.room.dismiss(report)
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
                self.source_version += 1
                await self.inspection.act("jump")
            elif op in ("test", "control"):
                await self.verify(self.find(body.get("id")), clear=op == "control")
            elif op == "remove-waiter":
                if not self.room or self.room.access.id != body.get("room"):
                    raise Refused("This playtest has changed.")
                waiting = next((p for p in self.room.waiting if p.name == body.get("name")), None)
                if not waiting:
                    raise Refused("That player is no longer in line.")
                await self.room.release(waiting)
            elif op in ("release", "recover"):
                slot = body.get("seat")
                if not self.room or type(slot) is not int or slot not in range(1, len(self.room.seats) + 1):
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
        except library.StorageFull as exc:
            raise Refused(str(exc), 507) from exc
        except InUse as exc:
            raise Refused(str(exc)) from exc
        finally:
            try:
                if self.ops.monitoring and op in {
                    "save-results",
                    "collect-results",
                    "forget-results",
                    "end",
                    "save-check",
                    "forget-check",
                    "save-start",
                    "keep",
                    "forget-save",
                }:
                    await self.ops.refresh_capacity()
            finally:
                self.busy = ""
                self.notify()

    async def maintain_room(self):
        r = self.room
        if not r or self.archived or self.ops.draining:
            return
        if r.closed:
            if not self.busy and self.ops.reachable and time.monotonic() >= r.cleanup_after:
                await self.command(self.secret, {"op": "end"})
            return
        if r.preparing:
            return
        if not r.active:
            if not self.busy and not r.pending and (not r.collection.holding or r.collection.due()):
                await self.command(self.secret, {"op": "end"})
            return
        try:
            await r.expire()
        finally:
            await r.repair()
            if self.room is r:
                await collection.when_full(self, r, MAX_REPORTS)

    async def maintain(self, stop):
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), 2)
                return
            except TimeoutError:
                pass
            try:
                await self.maintain_room()
            except Refused as exc:
                log.warning("Room maintenance deferred (%s)", exc.status)
            except Exception:
                log.exception("Seat maintenance failed")
