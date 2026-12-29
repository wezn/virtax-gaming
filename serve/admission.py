"""Room access. Credentials are random, short-lived and never written to a log."""

import hmac
import ipaddress
import secrets
import time
from collections import deque
from dataclasses import dataclass, field

SLOTS = 3
MAX_SEATS = 8
MAX_QUEUE = 12
VIEW_SECONDS = 8 * 60
MAX_PASSES = 24
PASS_SECONDS = 10 * 60


class Refused(Exception):
    """An expected, safe-to-display error."""

    def __init__(self, message, status=409, *, retry_after=None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def new_key():
    return secrets.token_urlsafe(32)


def secret_equal(a, b):
    return isinstance(a, str) and a.isascii() and bool(b) and secrets.compare_digest(a, b)


def until(deadline):
    return round((time.time() + deadline - time.monotonic()) * 1000)


@dataclass(frozen=True)
class Limits:
    seats: int = SLOTS
    queue: int = MAX_QUEUE
    turn: int = VIEW_SECONDS
    per_ip: int = 0
    ready: int = 0

    def __post_init__(self):
        for name, value, low, high in (
            ("seats", self.seats, 1, MAX_SEATS),
            ("queue", self.queue, 0, 64),
            ("turn length in seconds", self.turn, 60, 1800),
            ("players per IP", self.per_ip, 0, 72),
        ):
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"Choose {name} between {low} and {high}")
        if type(self.ready) is not int or (self.ready != 0 and not 10 <= self.ready <= 120):
            raise ValueError("Choose 0 to start immediately or 10 to 120 seconds to accept a queued turn")


class Window:
    """Small fixed-memory operation budget on a single event loop."""

    def __init__(self, count, seconds):
        self.count = count
        self.seconds = seconds
        self.events = deque()

    def check(self):
        now = time.monotonic()
        while self.events and self.events[0] <= now - self.seconds:
            self.events.popleft()
        if len(self.events) >= self.count:
            wait = int(self.events[0] + self.seconds - now) + 1
            raise Refused("Too many requests. Try again shortly.", 429, retry_after=wait)
        self.events.append(now)


@dataclass(frozen=True)
class Pass:
    deadline: float
    id: str = field(default_factory=lambda: secrets.token_hex(5))
    token: str = field(default_factory=new_key, repr=False)


@dataclass(frozen=True)
class Link:
    id: str = field(default_factory=lambda: secrets.token_hex(8))
    token: str = field(default_factory=new_key, repr=False)


class Admission:
    def __init__(self, *, private=False):
        self.id = secrets.token_hex(8)
        self.invite = new_key()
        self.private = private
        self.paused = False
        self.passes: dict[str, Pass] = {}
        self.listing: Link | None = None
        self._salt = secrets.token_bytes(32)

    def identity(self, address):
        """A room-local comparison value. Never serialize addresses or digests in client state."""
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise Refused("The viewer proxy is missing its client address.", 503) from exc
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return hmac.digest(self._salt, ip.packed, "sha256")

    def expire(self):
        now = time.monotonic()
        for token in list(self.passes):
            if self.passes[token].deadline <= now:
                del self.passes[token]

    def validate(self, token):
        self.expire()
        public = not self.private and (
            secret_equal(token, self.invite) or (self.listing and secret_equal(token, self.listing.token))
        )
        if not public and (not isinstance(token, str) or token not in self.passes):
            raise Refused("This link has expired or was already used. Ask the creator for a new one.", 410)
        if self.paused:
            raise Refused("The creator paused new arrivals. Try this link when the room reopens.", 409)

    def change(self, request, deadline):
        if request.get("room") != self.id:
            raise Refused("This playtest has changed. Open the room controls again.")
        self.expire()
        action = request.get("action")
        if action in ("pause", "resume"):
            self.paused = action == "pause"
        elif action in ("public", "private", "rotate"):
            self.listing = None
            if action == "rotate":
                self.passes.clear()
            else:
                self.private = action == "private"
            self.invite = new_key()
        elif action == "pass":
            if len(self.passes) >= MAX_PASSES:
                raise Refused("Revoke an unused pass before creating another.")
            entry = Pass(min(deadline, time.monotonic() + PASS_SECONDS))
            self.passes[entry.token] = entry
            # The secret is returned once, directly to the requesting creator.
            return {"pass": entry.token, "id": entry.id, "expires": until(entry.deadline)}
        elif action == "revoke":
            entry = next((p for p in self.passes.values() if p.id == request.get("id")), None)
            if not entry:
                raise Refused("That pass is no longer available.", 410)
            del self.passes[entry.token]
        else:
            raise Refused("Unknown room control.", 400)
        return None

    def view(self):
        return {
            "id": self.id,
            "private": self.private,
            "paused": self.paused,
            "passes": [{"id": p.id, "expires": until(p.deadline)} for p in self.passes.values()],
        }
