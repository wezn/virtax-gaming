"""Short-lived, per-credential receipts for HTTP requests with uncertain delivery."""

import asyncio
import hashlib
import json
import re
import time
from dataclasses import dataclass, field

from .admission import Refused

RETAIN_SECONDS = 120
MAX_RECEIPTS = 128


def request_key(value):
    if value is None:
        return None  # Legacy local tools send one request and never retry it.
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise Refused("Expected a random request ID.", 400)
    return value


@dataclass
class Receipt:
    fingerprint: bytes
    done: asyncio.Event = field(default_factory=asyncio.Event)
    expires: float = 0
    result: dict | None = None
    refused: tuple[str, int] | None = None

    async def read(self):
        await self.done.wait()
        if self.refused:
            raise Refused(*self.refused)
        return self.result


class Receipts:
    def __init__(self):
        self.items: dict[str, Receipt] = {}

    async def apply(self, key, command, ticket, body):
        if key is None:
            return await command(ticket, body)
        now = time.monotonic()
        for name, saved in list(self.items.items()):
            if saved.done.is_set() and saved.expires <= now:
                del self.items[name]
        # Keep a fingerprint only. Do not retain a note, ticket or traceback.
        fingerprint = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).digest()
        prior = self.items.get(key)
        if prior:
            if prior.fingerprint != fingerprint:
                raise Refused("That request ID was used for a different action.")
            return await prior.read()
        if len(self.items) >= MAX_RECEIPTS:
            raise Refused("Too many recent actions. Try again shortly.", 429, retry_after=5)
        receipt = self.items[key] = Receipt(fingerprint)
        try:
            receipt.result = await command(ticket, body)
            return receipt.result
        except Refused as exc:
            receipt.refused = (str(exc), exc.status)
            raise
        except BaseException:
            # The game may already have advanced. Do not repeat the command.
            receipt.refused = ("Move could not be confirmed. Check the current game.", 503)
            raise
        finally:
            receipt.expires = time.monotonic() + RETAIN_SECONDS
            receipt.done.set()
