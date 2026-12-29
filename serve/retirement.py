"""Retry cleanup only for detached resources that can never re-enter a room."""

import asyncio
import contextlib
import logging
import time

log = logging.getLogger(__name__)
LIMIT = 8


class Retirements:
    def __init__(self, engine):
        self.engine = engine
        self.pending = {}
        self.delay = 5
        self.retry_at = 0

    @property
    def full(self):
        return len(self.pending) >= LIMIT

    def check(self):
        if self.full:
            raise RuntimeError("Waiting for worker cleanup before making any more copies.")

    async def _release(self, name, checkpoint):
        if checkpoint:
            await self.engine.discard(name)
        else:
            await self.engine.remove(name)

    async def abandon(self, name, *, checkpoint=False):
        # The durable Virtax lease still lists everything until a deletion is confirmed.
        # Never use for a live report, a protected point or a still-assigned game.
        try:
            async with asyncio.timeout(15):
                await self._release(name, checkpoint)
        except (Exception, asyncio.CancelledError) as exc:
            if not self.pending:
                self.retry_at = time.monotonic() + self.delay
            self.pending[name] = checkpoint
            if isinstance(exc, asyncio.CancelledError):
                raise
            log.warning("Deferred cleanup of a retired worker resource (%s)", type(exc).__name__)

    async def retry(self, stop=None):
        if not self.pending or time.monotonic() < self.retry_at:
            return
        # Only studio maintenance calls retry. New retirements can arrive during an await.
        for name, checkpoint in list(self.pending.items()):
            if stop and stop.is_set():
                break
            try:
                async with asyncio.timeout(15):
                    await self._release(name, checkpoint)
            except Exception as exc:
                log.warning("Worker cleanup still pending (%s)", type(exc).__name__)
            else:
                del self.pending[name]
        self.delay = min(self.delay * 2, 60) if self.pending else 5
        self.retry_at = time.monotonic() + self.delay

    async def watch(self, stop):
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), 2)
            except TimeoutError:
                await self.retry(stop)

    @contextlib.asynccontextmanager
    async def monitor(self):
        """Finish any cleanup in flight before the enclosing engine releases its lease."""
        stop = asyncio.Event()
        job = asyncio.create_task(self.watch(stop))
        try:
            yield
        finally:
            stop.set()
            await job
