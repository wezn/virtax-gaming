"""Bounded, low-cardinality telemetry. No player labels, notes, URLs or worker identities."""

import asyncio
import logging
import os
import shutil
import time
from collections import deque
from pathlib import Path

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest

from . import retention
from .sizing import RoomBudget
from .storage import GIB, gib_setting

log = logging.getLogger(__name__)
PROBE_INTERVAL = 8
STALE_SECONDS = 30
ACTION_NAMES = frozenset(
    "dash pulse retry undo report move jump share end reset take back present control test dismiss keep "
    "access card extend release recover remove-waiter leave lobby open-save close-save verify-save classify "
    "forget-save save-results collect-results forget-results use-save use-view undo-source switch-game "
    "run-tests stop-tests auto-results start-turn apply-build save-start save-check forget-check new-board".split()
)


def runtime_stats():
    """Linux process gauges are distinct from the GPU worker and native guests."""
    try:
        pages = int(Path("/proc/self/statm").read_text().split()[1])
        descriptors = len(os.listdir("/proc/self/fd"))
        return pages * os.sysconf("SC_PAGE_SIZE"), descriptors
    except (OSError, ValueError, IndexError):
        return None, None


class Operations:
    def __init__(self, studio):
        self.studio = studio
        self.draining = False
        self.monitoring = False
        self.worker_ok = True
        self.failures = 0
        self.checked = 0.0
        self.free = None
        self.memory = None
        self.reserve = gib_setting("PTM_RESERVE_GIB", 4)
        self.capacity = None
        self.capacity_lock = asyncio.Lock()
        self.stream_views = set()
        self.events = deque(maxlen=40)
        self.registry = CollectorRegistry()
        self.started = time.monotonic()
        self.actions = Histogram(
            "ptm_action_seconds",
            "Action duration including worker time.",
            ["role", "action", "result"],
            buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 16, 32, 64, 128),
            registry=self.registry,
        )
        self.joins = Counter(
            "ptm_admissions", "Seat and queue admission requests.", ["result"], registry=self.registry
        )
        self.lobby_requests = Counter(
            "ptm_lobby_requests",
            "Valid lobby link requests by operation and rate limit decision.",
            ["kind", "result"],
            registry=self.registry,
        )
        self.offers = Counter(
            "ptm_turn_offers",
            "Resolved turn offers for queued viewers.",
            ["result"],
            registry=self.registry,
        )
        self.requests = Counter(
            "ptm_http_requests",
            "HTTP requests by listener and response class.",
            ["listener", "result"],
            registry=self.registry,
        )
        self.frames = Counter(
            "ptm_frames", "Complete images and regions sent to browsers.", ["role"], registry=self.registry
        )
        self.sent = Counter(
            "ptm_frame_bytes", "Image payload bytes sent.", ["role"], registry=self.registry
        )
        self.repairs = Counter(
            "ptm_seat_repairs", "Unavailable seat repair attempts.", ["result"], registry=self.registry
        )
        self.gauges = {}
        for key, help_text in {
            "ready": "Whether the studio is ready to play.",
            "uptime_seconds": "Time since studio startup.",
            "studio_resident_bytes": "Resident bytes of the studio process.",
            "studio_open_files": "Open file descriptors in the studio process.",
            "worker_reachable": "Whether the most recent worker connection is healthy.",
            "worker_probe_age_seconds": "Time since the last successful inventory check.",
            "worker_disk_free_bytes": "Available bytes on the worker filesystem.",
            "worker_memory_available_bytes": "Available worker memory.",
            "new_room_seats": "Estimated seats for the next room while the source is idle.",
            "guests": "Guest machines owned by this studio.",
            "points": "Restore points owned by this studio.",
            "sockets": "Authenticated browser sockets.",
            "stream_views": "Current read-only stream sockets sent at least one complete display update.",
            "lobby_kept": "Whether the active lobby link is kept across restarts.",
            "recovery_enabled": "Whether this studio protects the room on the worker.",
            "room_active": "One while a room is live.",
            "lobby_open": "One when a stream lobby link is active.",
            "room_listed": "One when the room is visible through the stream lobby.",
            "joins_paused": "One while admission is paused.",
            "seats": "Configured player seats.",
            "playing": "Occupied seats.",
            "offline": "Unavailable seats.",
            "waiting": "Waiting players.",
            "returns": "Submitted games still in this room.",
            "receipts": "Finished players viewing a read-only result after seat release.",
            "awaiting_start": "Occupied seats reserved for a viewer to start their turn.",
            "pending_returns": "Player captures awaiting confirmation.",
            "auto_results": "Automatic private results collection enabled for the room.",
            "results_save_failed": "Automatic or final save awaiting retry.",
            "unsaved_results": "Reports held privately after a failed final save at room expiry.",
            "cleanup_pending": "Retired worker resources awaiting confirmed removal.",
            **retention.GAUGES,
        }.items():
            self.gauges[key] = Gauge("ptm_" + key, help_text, registry=self.registry)

    @property
    def reachable(self):
        if not self.monitoring:
            return True
        return self.worker_ok and self.checked > 0 and time.monotonic() - self.checked < STALE_SECONDS

    @property
    def pressure(self):
        return self.studio.engine.hardware and self.free is not None and self.free < self.reserve + GIB

    @property
    def new_room_seats(self):
        s = self.studio
        if (
            not s.engine.hardware
            or not self.reachable
            or s.stage != "ready"
            or s.room
            or s.saved_session
            or self.free is None
            or self.memory is None
        ):
            return None
        budget = RoomBudget(s.limits.seats, self.reserve, captures=1)
        return budget.capacity(self.memory, self.free)

    @property
    def sizing_warning(self):
        count = self.new_room_seats
        if count is None or count >= self.studio.limits.seats:
            return ""
        return (
            f"Low worker resources. Estimated room capacity is {count} of {self.studio.limits.seats} seats"
        )

    @property
    def storage_warnings(self):
        if not self.capacity:
            return {}
        return {
            k: v
            for k, v in (
                ("results", self.capacity.batches.warning),
                ("history", self.capacity.checks.warning),
                ("library", self.capacity.archive_warning),
            )
            if v
        }

    async def refresh_capacity(self):
        # Serialize post-write refreshes with the periodic scan. A slower, older
        # scan must never overwrite the result of a just-completed deletion.
        async with self.capacity_lock:
            previous = self.storage_warnings
            self.capacity = await asyncio.to_thread(
                retention.Capacity.measure, self.reserve, self.studio.engine.hardware
            )
            if self.storage_warnings != previous:
                self.studio.notify()

    @property
    def startup_issue(self):
        s = self.studio
        if self.draining:
            return "Studio shutting down"
        if s.stage == "checking":
            return "Checking the studio"
        if s.stage != "ready":
            return "Startup failed" if s.stage == "error" else "Starting the game"
        if not self.reachable:
            return "Worker unavailable"
        if self.pressure:
            return "Low worker disk space"
        if s.engine.retired.full:
            return "Waiting for worker cleanup"
        if s.room and s.room.closed and not s.archived:
            return "Finishing room cleanup"
        if s.source and (s.source.dead or s.source.broken):
            return "Restore the source game"
        if s.room and s.room.active and all(seat.op == "offline" for seat in s.room.seats):
            return "All seats unavailable"
        return ""

    @property
    def reason(self):
        issue = self.startup_issue
        if not issue and self.studio.room and self.studio.room.collection.holding:
            return "Expired room awaiting results storage"
        return issue

    def event(self, name):
        self.events.appendleft({"time": round(time.time() * 1000), "event": name})
        log.info("Studio event · %s", name)

    def action(self, role, op, status, elapsed):
        key = op if isinstance(op, str) and op in ACTION_NAMES else "unknown"
        self.actions.labels(role, key, status).observe(elapsed)
        if status == "ok" and key in {
            "share",
            "lobby",
            "end",
            "keep",
            "save-start",
            "dismiss",
            "report",
            "card",
            "access",
            "extend",
            "open-save",
            "close-save",
            "forget-save",
            "save-results",
            "collect-results",
            "forget-results",
            "use-view",
            "use-save",
            "undo-source",
            "switch-game",
            "new-board",
            "apply-build",
            "run-tests",
            "save-check",
            "forget-check",
            "stop-tests",
            "auto-results",
            "test",
            "control",
            "recover",
        }:
            self.event(key)

    def stats(self):
        s = self.studio
        r = s.room if s.room and s.room.active else None
        collection = s.room.collection if s.room and not s.room.closed else None
        engines = [s.engine]
        if s.saved_session:
            engines.append(s.saved_session.engine)
        rss, files = runtime_stats()
        return {
            "ready": not self.reason,
            "uptime_seconds": int(time.monotonic() - self.started),
            "studio_resident_bytes": rss,
            "studio_open_files": files,
            "worker_reachable": self.reachable,
            "worker_probe_age_seconds": round(time.monotonic() - self.checked, 2) if self.checked else None,
            "worker_disk_free_bytes": self.free,
            "worker_memory_available_bytes": self.memory,
            "new_room_seats": self.new_room_seats,
            "guests": sum(len(v.machines) for v in engines),
            "points": sum(len(v.points) for v in engines),
            "cleanup_pending": sum(len(v.retired.pending) for v in engines),
            "sockets": len(s.events),
            "stream_views": len(self.stream_views),
            "lobby_kept": bool(s.lobby and s.lobby_file and s.lobby_file.saved),
            "recovery_enabled": s.journal is not None,
            "room_active": bool(r),
            "lobby_open": bool(s.lobby),
            "room_listed": bool(r and r.access.listing),
            "joins_paused": bool(r and r.access.paused),
            "seats": s.limits.seats,
            "playing": sum(seat.player is not None for seat in r.seats) if r else 0,
            "awaiting_start": sum(bool(seat.player and seat.player.offer_until) for seat in r.seats)
            if r
            else 0,
            "offline": sum(seat.op == "offline" for seat in r.seats) if r else 0,
            "waiting": len(r.waiting) if r else 0,
            "returns": len(r.reports) if r else 0,
            "receipts": sum(bool(p.finished) for p in r.players.values()) if r else 0,
            "pending_returns": r.pending if r else 0,
            "auto_results": bool(collection and collection.enabled),
            "results_save_failed": bool(collection and collection.retry_at),
            "unsaved_results": len(s.room.reports) if collection and collection.holding else 0,
            **(self.capacity.metrics() if self.capacity else dict.fromkeys(retention.GAUGES)),
        }

    def summary(self):
        return self.stats() | {
            "stage": self.studio.stage,
            "reason": self.reason,
            "sizing_warning": self.sizing_warning,
            "storage_warnings": self.storage_warnings,
            "events": list(self.events),
            "engine": self.studio.engine.label,
            "reserve": self.reserve,
        }

    def prometheus(self):
        for key, value in self.stats().items():
            self.gauges[key].set(float("nan") if value is None else value)
        return generate_latest(self.registry)

    async def probe(self):
        """One inventory read per studio, never a worker round-trip per health request."""
        s = self.studio
        engine = s.engine
        was = self.reason
        sizing = self.sizing_warning
        self.monitoring = True
        # Compare only games that existed before the request. Concurrent restores
        # can legitimately publish a newer machine while the inventory is in flight.
        games = [s.source, s.inspection]
        if s.room:
            games.extend(seat.game for seat in s.room.seats)
        try:
            if engine.hardware:
                data = await engine.api(timeout=5)
                node = data["node"]
                if not (node["display"] and node["virgl"] and node["vgpu"]):
                    raise RuntimeError("Worker graphics support unavailable")
                self.memory = node["available_kib"] * 1024
                self.free = shutil.disk_usage(engine.home).free
                running = {m["name"] for m in data["machines"] if m["phase"] in ("running", "paused")}
            else:
                running = {name for name, proc in engine.machines.items() if proc.returncode is None}
                self.free = shutil.disk_usage(engine.root).free
            self.checked = time.monotonic()
            self.failures = 0
            self.worker_ok = True
            for game in games:
                # A close can stop the guest before the worker confirms disk
                # removal. Let the operation that owns the lock finish first.
                if (
                    game
                    and not game.dead
                    and not game.broken
                    and not game.lock.locked()
                    and game.name not in running
                ):
                    game.broken = True
                    self.event("game unavailable")
                    s.notify()
        except Exception:
            self.failures += 1
            if self.failures >= 2 or not self.checked:
                self.worker_ok = False
            if self.failures in (1, 2):
                log.warning("Worker health probe failed")
        if self.reason != was:
            self.event(self.reason or "ready")
            s.notify()
        elif self.sizing_warning != sizing:
            s.notify()
        await self.refresh_capacity()

    async def watch(self, stop):
        if not self.monitoring:
            await self.probe()
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), PROBE_INTERVAL)
            except TimeoutError:
                await self.probe()
