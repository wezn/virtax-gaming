"""Desktop app sign-in: a loopback redirect with PKCE (RFC 8252 and RFC 7636).

The app opens /desktop in the player's ordinary browser. The signed-in player
approves it there, and the browser carries a one-time code to the app on
127.0.0.1. Only the app knows the verifier that exchanges the code for its own
revocable session. The app never sees the browser's cookie.
"""

import base64
import hashlib
import re
import secrets
import time
from dataclasses import dataclass
from urllib.parse import urlencode

from tools.launcher.accounts import AccessDenied, digest

VERSION = 1
CODE_SECONDS = 60
SYSTEMS = {"linux": "Linux", "windows": "Windows", "macos": "macOS"}
# 32 random bytes or a SHA-256 digest in unpadded base64url.
VALUE = re.compile(r"[A-Za-z0-9_-]{43}")
VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")
EXPIRED = "This connection expired. Start again from the app."


def request(data):
    """Return a checked connection request, or raise ValueError."""
    match data:
        case {"challenge": str(challenge), "state": str(state), "port": int(port), "system": str(system)}:
            if (
                len(data) == 4
                and VALUE.fullmatch(challenge)
                and VALUE.fullmatch(state)
                and type(port) is int
                and 1024 <= port <= 65535
                and system in SYSTEMS
            ):
                return dict(data)
    raise ValueError("Start again from the app.")


def page(data):
    """The approval page for a checked request. The fragment never reaches a server."""
    return "/desktop#" + urlencode(data)


@dataclass(frozen=True)
class Approval:
    challenge: str
    system: str
    remember: bool
    session: object
    expires: float


class Codes:
    """One-time codes, held in memory. A server restart only means connecting again."""

    def __init__(self, accounts, clock=time.time):
        self.accounts = accounts
        self.clock = clock
        self.waiting = {}

    def approve(self, session, challenge, system, remember):
        if (
            not isinstance(challenge, str)
            or not VALUE.fullmatch(challenge)
            or not isinstance(system, str)
            or system not in SYSTEMS
            or type(remember) is not bool
        ):
            raise ValueError("Start again from the app.")
        now = self.clock()
        # Each browser session has at most one open code, so this stays small.
        self.waiting = {
            k: a for k, a in self.waiting.items() if a.expires > now and a.session.id != session.id
        }
        code = secrets.token_urlsafe(32)
        self.waiting[digest(code)] = Approval(challenge, system, remember, session, now + CODE_SECONDS)
        return code

    def redeem(self, code, verifier):
        """Spend a code for a new session. Any failure spends it too."""
        approval = (
            self.waiting.pop(digest(code), None) if isinstance(code, str) and code.isascii() else None
        )
        if (
            approval is None
            or approval.expires <= self.clock()
            or not isinstance(verifier, str)
            or not VERIFIER.fullmatch(verifier)
        ):
            raise AccessDenied(EXPIRED)
        proof = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
        if not secrets.compare_digest(proof, approval.challenge.encode()):
            raise AccessDenied(EXPIRED)
        return self.accounts.start_session(
            approval.session.user,
            remember=approval.remember,
            auth_time=approval.session.auth_time,
            desktop=SYSTEMS[approval.system],
            approved_by=approval.session.id,
        )
