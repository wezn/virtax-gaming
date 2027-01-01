"""Invite-only player identities, server sessions and devices for the player server.

The owner's private bookmark and optional Tailscale route never use this store.
A player identity is the provider's issuer and subject, bound once to a stable
internal ID by redeeming a single-use invite. Session cookies hold only a random
token. The database keeps its SHA-256 digest.
"""

import hashlib
import json
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from tools.launcher import identity
from tools.launcher.library import DATA, ID

DATABASE = DATA / "accounts.sqlite3"
PLAYERS = DATA / "players"
# Explicit roles. Owners never appear here: the owner keeps the private bookmark.
ROLES = frozenset({"player"})
USER = identity.PLAYER
INVITE = re.compile(r"([0-9a-f]{8})\.([A-Za-z0-9_-]{43})")

MINUTE, HOUR, DAY = 60, 3600, 86400
INVITE_DEFAULT = DAY
INVITE_LONGEST = 7 * DAY
# A remembered device returns without signing in until either limit passes.
REMEMBERED = {"idle": 14 * DAY, "absolute": 30 * DAY}
# A temporary session ends with the browser and soon after it goes unused.
TEMPORARY = {"idle": 2 * HOUR, "absolute": 12 * HOUR}
ROTATE_AFTER = DAY
# Parallel requests can still carry the previous token for a short time.
ROTATION_GRACE = MINUTE
# Device removal and signing out everywhere need a recent provider sign-in.
REAUTHENTICATE = 10 * MINUTE
SEEN_RESOLUTION = MINUTE

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    role TEXT NOT NULL,
    games TEXT NOT NULL,
    created INTEGER NOT NULL,
    revoked INTEGER
);
CREATE TABLE IF NOT EXISTS identities (
    issuer TEXT NOT NULL,
    subject TEXT NOT NULL,
    user_id TEXT NOT NULL UNIQUE REFERENCES users(id),
    created INTEGER NOT NULL,
    PRIMARY KEY (issuer, subject)
);
CREATE TABLE IF NOT EXISTS invites (
    id TEXT PRIMARY KEY,
    digest BLOB NOT NULL,
    label TEXT NOT NULL,
    role TEXT NOT NULL,
    games TEXT NOT NULL,
    created INTEGER NOT NULL,
    expires INTEGER NOT NULL,
    redeemed INTEGER,
    user_id TEXT REFERENCES users(id),
    revoked INTEGER
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    digest BLOB NOT NULL UNIQUE,
    previous BLOB,
    previous_until INTEGER,
    user_id TEXT NOT NULL REFERENCES users(id),
    remember INTEGER NOT NULL,
    device TEXT NOT NULL,
    csrf TEXT NOT NULL,
    created INTEGER NOT NULL,
    rotated INTEGER NOT NULL,
    seen INTEGER NOT NULL,
    auth_time INTEGER NOT NULL,
    absolute INTEGER NOT NULL,
    revoked INTEGER
);
CREATE INDEX IF NOT EXISTS sessions_previous ON sessions(previous);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS pairing (
    device BLOB PRIMARY KEY,
    code BLOB NOT NULL UNIQUE,
    origin TEXT NOT NULL,
    remember INTEGER NOT NULL,
    expires INTEGER NOT NULL,
    interval INTEGER NOT NULL,
    next_poll INTEGER NOT NULL,
    approved INTEGER,
    approver TEXT REFERENCES sessions(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS pairing_attempts (
    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    started INTEGER NOT NULL,
    attempts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS native_devices (
    session TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    origin TEXT NOT NULL,
    access BLOB NOT NULL UNIQUE,
    access_until INTEGER NOT NULL,
    rotations INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS refreshes (
    digest BLOB PRIMARY KEY,
    session TEXT NOT NULL REFERENCES native_devices(session) ON DELETE CASCADE,
    used INTEGER
);
CREATE INDEX IF NOT EXISTS refreshes_session ON refreshes(session);
"""


class AccessDenied(Exception):
    """A user-facing reason that never names an account, invite or token."""


def digest(secret):
    return hashlib.sha256(secret.encode()).digest()


def label(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 40 or not value.isprintable():
        raise ValueError("Use a label of up to 40 characters.")
    return value.strip()


def games_list(value):
    if (
        not isinstance(value, (list, tuple))
        or not value
        or len(value) > 64
        or not all(isinstance(key, str) and ID.fullmatch(key) for key in value)
    ):
        raise ValueError("Choose at least one game by its library ID.")
    return sorted(set(value))


def device_name(agent):
    """A coarse label for the device list. Never store the full User-Agent or an address."""
    agent = agent or ""
    browser = next(
        (
            name
            for token, name in (
                ("Edg/", "Edge"),
                ("Firefox/", "Firefox"),
                ("Chrome/", "Chrome"),
                ("Safari/", "Safari"),
            )
            if token in agent
        ),
        "Browser",
    )
    system = next(
        (
            name
            for token, name in (
                ("Android", "Android"),
                ("iPhone", "iPhone"),
                ("iPad", "iPad"),
                ("Windows", "Windows"),
                ("Mac OS X", "macOS"),
                ("CrOS", "ChromeOS"),
                ("Linux", "Linux"),
            )
            if token in agent
        ),
        "",
    )
    return f"{browser} on {system}" if system else browser


@dataclass(frozen=True)
class User:
    id: str
    label: str
    role: str
    games: tuple[str, ...]

    def contract(self):
        """The identity shared with the library, persistence and native agents.

        Agents receive only the stable internal ID and role. Provider issuers,
        subjects, names and email addresses stay in this database.
        """
        return {"player": self.id, "role": self.role, "games": list(self.games)}


@dataclass(frozen=True, repr=False)
class Session:
    id: str
    user: User
    remember: bool
    csrf: str
    auth_time: int
    expires: int
    # A replacement token when this request rotated the session.
    token: str | None = None
    native: bool = False

    def recent(self, now):
        return not self.native and 0 < self.auth_time <= now and now - self.auth_time <= REAUTHENTICATE


class Accounts:
    def __init__(self, path=DATABASE, *, clock=time.time, players=PLAYERS):
        self.path = Path(path)
        self.clock = clock
        self.players = Path(players)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.touch(mode=0o600, exist_ok=True)
        self.path.chmod(0o600)
        with self.connect() as db:
            db.executescript(SCHEMA)

    def now(self):
        return int(self.clock())

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=10, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA journal_mode = WAL")
            yield db

    @contextmanager
    def transaction(self):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    # Invites -----------------------------------------------------------------

    def invite(self, games, *, name, role="player", lifetime=INVITE_DEFAULT):
        """Return the one-time code. Only its digest is stored."""
        if role not in ROLES:
            raise ValueError("Unknown role.")
        if not isinstance(lifetime, int) or not MINUTE <= lifetime <= INVITE_LONGEST:
            raise ValueError("Invites expire after one minute to seven days.")
        games = games_list(games)
        name = label(name)
        now = self.now()
        with self.transaction() as db:
            while True:
                key = secrets.token_hex(4)
                if not db.execute("SELECT 1 FROM invites WHERE id = ?", (key,)).fetchone():
                    break
            secret = secrets.token_urlsafe(32)
            db.execute(
                "INSERT INTO invites (id, digest, label, role, games, created, expires)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (key, digest(secret), name, role, json.dumps(games), now, now + lifetime),
            )
        return f"{key}.{secret}"

    def check_invite(self, code, db=None):
        """Return the invite row for a valid, unredeemed and unexpired code."""
        match = INVITE.fullmatch(code) if isinstance(code, str) else None
        if not match:
            raise AccessDenied("This invite link is incomplete. Ask for a new one.")
        key, secret = match.groups()
        with self.connect() if db is None else _same(db) as conn:
            row = conn.execute("SELECT * FROM invites WHERE id = ?", (key,)).fetchone()
        if not row or not secrets.compare_digest(row["digest"], digest(secret)):
            raise AccessDenied("This invite link is incomplete. Ask for a new one.")
        if row["revoked"] is not None:
            raise AccessDenied("This invite was cancelled. Ask for a new one.")
        if row["redeemed"] is not None:
            raise AccessDenied("This invite was already used. Sign in with the account that used it.")
        if row["expires"] <= self.now():
            raise AccessDenied("This invite has expired. Ask for a new one.")
        return row

    def revoke_invite(self, key):
        with self.transaction() as db:
            changed = db.execute(
                "UPDATE invites SET revoked = ? WHERE id = ? AND revoked IS NULL AND redeemed IS NULL",
                (self.now(), key),
            ).rowcount
        return bool(changed)

    def invites(self):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM invites ORDER BY created").fetchall()
        now = self.now()
        return [
            {
                "id": row["id"],
                "label": row["label"],
                "role": row["role"],
                "games": json.loads(row["games"]),
                "expires": row["expires"],
                "state": (
                    "revoked"
                    if row["revoked"] is not None
                    else "redeemed"
                    if row["redeemed"] is not None
                    else "expired"
                    if row["expires"] <= now
                    else "open"
                ),
                "user": row["user_id"],
            }
            for row in rows
        ]

    # Users -------------------------------------------------------------------

    def _user(self, row):
        return User(row["id"], row["label"], row["role"], tuple(json.loads(row["games"])))

    def user(self, user_id):
        with self.connect() as db:
            row = db.execute("SELECT * FROM users WHERE id = ? AND revoked IS NULL", (user_id,)).fetchone()
        return self._user(row) if row else None

    def users(self):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM users ORDER BY created").fetchall()
            active = {
                row["user_id"]: row["n"]
                for row in db.execute(
                    "SELECT user_id, COUNT(*) AS n FROM sessions WHERE revoked IS NULL"
                    " AND absolute > ? GROUP BY user_id",
                    (self.now(),),
                )
            }
        return [
            {
                "id": row["id"],
                "label": row["label"],
                "role": row["role"],
                "games": json.loads(row["games"]),
                "revoked": row["revoked"] is not None,
                "devices": active.get(row["id"], 0),
            }
            for row in rows
        ]

    def sign_in(self, issuer, subject, *, invite=None):
        """Map a verified provider identity to a player, redeeming an invite once."""
        if not issuer or not subject or not isinstance(issuer, str) or not isinstance(subject, str):
            raise AccessDenied("The sign-in provider did not identify the account.")
        now = self.now()
        with self.transaction() as db:
            row = db.execute(
                "SELECT users.* FROM identities JOIN users ON users.id = identities.user_id"
                " WHERE issuer = ? AND subject = ?",
                (issuer, subject),
            ).fetchone()
            if row:
                if row["revoked"] is not None:
                    raise AccessDenied("This account no longer has access.")
                # Never spend an invite on an account that already exists.
                return self._user(row)
            if invite is None:
                raise AccessDenied("This account hasn't been invited. Ask the host for an invite link.")
            ticket = self.check_invite(invite, db)
            while True:
                user_id = "u" + secrets.token_hex(6)
                if not db.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone():
                    break
            db.execute(
                "INSERT INTO users (id, label, role, games, created) VALUES (?, ?, ?, ?, ?)",
                (user_id, ticket["label"], ticket["role"], ticket["games"], now),
            )
            db.execute(
                "INSERT INTO identities (issuer, subject, user_id, created) VALUES (?, ?, ?, ?)",
                (issuer, subject, user_id, now),
            )
            # Single use, even when two browsers redeem the same code at once.
            if (
                db.execute(
                    "UPDATE invites SET redeemed = ?, user_id = ? WHERE id = ? AND redeemed IS NULL"
                    " AND revoked IS NULL AND expires > ?",
                    (now, user_id, ticket["id"], now),
                ).rowcount
                != 1
            ):
                raise AccessDenied("This invite was already used. Sign in with the account that used it.")
            row = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        self.storage(user_id)
        return self._user(row)

    def storage(self, user_id):
        """Protected per-player storage. Only the host account can read it."""
        if not USER.fullmatch(user_id):
            raise ValueError("Invalid player ID")
        self.players.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder = self.players / user_id
        folder.mkdir(mode=0o700, exist_ok=True)
        folder.chmod(0o700)
        return folder

    def grant(self, user_id, games):
        with self.transaction() as db:
            changed = db.execute(
                "UPDATE users SET games = ? WHERE id = ? AND revoked IS NULL",
                (json.dumps(games_list(games)), user_id),
            ).rowcount
        return bool(changed)

    def revoke_user(self, user_id):
        now = self.now()
        with self.transaction() as db:
            changed = db.execute(
                "UPDATE users SET revoked = ? WHERE id = ? AND revoked IS NULL", (now, user_id)
            ).rowcount
            db.execute(
                "UPDATE sessions SET revoked = ? WHERE user_id = ? AND revoked IS NULL", (now, user_id)
            )
        return bool(changed)

    # Sessions ----------------------------------------------------------------

    def start_session(self, user, *, remember, auth_time, agent=""):
        now = self.now()
        limits = REMEMBERED if remember else TEMPORARY
        token = secrets.token_urlsafe(32)
        session_id = secrets.token_hex(8)
        csrf = secrets.token_urlsafe(24)
        with self.transaction() as db:
            db.execute(
                "INSERT INTO sessions (id, digest, user_id, remember, device, csrf, created, rotated,"
                " seen, auth_time, absolute) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    digest(token),
                    user.id,
                    int(bool(remember)),
                    device_name(agent),
                    csrf,
                    now,
                    now,
                    now,
                    min(int(auth_time), now),
                    now + limits["absolute"],
                ),
            )
        return token, Session(
            session_id, user, bool(remember), csrf, min(int(auth_time), now), now + limits["absolute"]
        )

    def resolve(self, token, *, touch=True, rotate=True, native_origin=None):
        """Cookies and native tokens use disjoint lookups and lifetimes."""
        if not isinstance(token, str) or not 20 <= len(token) <= 64:
            return None
        now = self.now()
        hashed = digest(token)
        native = native_origin is not None
        if native:
            clause = "n.access = ? AND n.origin = ? AND n.access_until > ?"
            params = (hashed, native_origin, now)
        else:
            clause = "n.session IS NULL AND (digest = ? OR (previous = ? AND previous_until > ?))"
            params = (hashed, hashed, now)
        with self.transaction() as db:
            row = db.execute(
                "SELECT sessions.*, users.label, users.role, users.games, users.revoked AS user_revoked"
                " FROM sessions JOIN users ON users.id = sessions.user_id"
                " LEFT JOIN native_devices n ON n.session = sessions.id WHERE " + clause,
                params,
            ).fetchone()
            if not row or row["revoked"] is not None or row["user_revoked"] is not None:
                return None
            limits = REMEMBERED if row["remember"] else TEMPORARY
            if now >= row["absolute"] or now >= row["seen"] + limits["idle"]:
                db.execute("UPDATE sessions SET revoked = ? WHERE id = ?", (now, row["id"]))
                return None
            replacement = None
            current = secrets.compare_digest(row["digest"], hashed)
            if not native and rotate and current and now - row["rotated"] >= ROTATE_AFTER:
                replacement = secrets.token_urlsafe(32)
                db.execute(
                    "UPDATE sessions SET digest = ?, previous = ?, previous_until = ?, rotated = ?, seen = ?"
                    " WHERE id = ?",
                    (digest(replacement), hashed, now + ROTATION_GRACE, now, now, row["id"]),
                )
            elif touch and now - row["seen"] >= SEEN_RESOLUTION:
                db.execute("UPDATE sessions SET seen = ? WHERE id = ?", (now, row["id"]))
        user = User(row["user_id"], row["label"], row["role"], tuple(json.loads(row["games"])))
        return Session(
            row["id"],
            user,
            bool(row["remember"]),
            row["csrf"],
            row["auth_time"],
            row["absolute"],
            replacement,
            native,
        )

    def alive(self, session_id):
        """A cheap check for open streams. Expiry needs a request to extend it."""
        now = self.now()
        with self.connect() as db:
            row = db.execute(
                "SELECT sessions.absolute, sessions.revoked, users.revoked AS user_revoked"
                " FROM sessions JOIN users ON users.id = sessions.user_id"
                " LEFT JOIN native_devices n ON n.session = sessions.id"
                " WHERE sessions.id = ? AND (n.session IS NULL OR n.access_until > ?)",
                (session_id, now),
            ).fetchone()
        return bool(
            row and row["revoked"] is None and row["user_revoked"] is None and now < row["absolute"]
        )

    def keep_alive(self, session_id):
        """Count a playing stream as use, so a long game never hits the idle limit."""
        with self.transaction() as db:
            db.execute(
                "UPDATE sessions SET seen = ? WHERE id = ? AND revoked IS NULL", (self.now(), session_id)
            )

    def reauthenticated(self, session_id, auth_time):
        """Record a fresh provider sign-in and issue a new token for the session."""
        now = self.now()
        token = secrets.token_urlsafe(32)
        with self.transaction() as db:
            changed = db.execute(
                "UPDATE sessions SET digest = ?, previous = NULL, previous_until = NULL, rotated = ?,"
                " seen = ?, auth_time = ? WHERE id = ? AND revoked IS NULL",
                (digest(token), now, now, min(int(auth_time), now), session_id),
            ).rowcount
        return token if changed else None

    def devices(self, user_id):
        now = self.now()
        with self.connect() as db:
            rows = db.execute(
                "SELECT id, remember, device, created, seen, absolute FROM sessions"
                " WHERE user_id = ? AND revoked IS NULL AND absolute > ? ORDER BY created",
                (user_id, now),
            ).fetchall()
        result = []
        for row in rows:
            limits = REMEMBERED if row["remember"] else TEMPORARY
            if now >= row["seen"] + limits["idle"]:
                continue
            result.append(
                {
                    "id": row["id"],
                    "name": row["device"],
                    "remembered": bool(row["remember"]),
                    "created": row["created"],
                    "seen": row["seen"],
                    "expires": min(row["absolute"], row["seen"] + limits["idle"]),
                }
            )
        return result

    def end_session(self, session_id, *, user_id=None):
        with self.transaction() as db:
            changed = db.execute(
                "UPDATE sessions SET revoked = ? WHERE id = ? AND revoked IS NULL"
                + (" AND user_id = ?" if user_id else ""),
                (self.now(), session_id, *([user_id] if user_id else [])),
            ).rowcount
        return bool(changed)

    def end_all(self, user_id):
        with self.transaction() as db:
            return db.execute(
                "UPDATE sessions SET revoked = ? WHERE user_id = ? AND revoked IS NULL",
                (self.now(), user_id),
            ).rowcount

    def revoked_users(self):
        with self.connect() as db:
            return {row["id"] for row in db.execute("SELECT id FROM users WHERE revoked IS NOT NULL")}


@contextmanager
def _same(db):
    yield db
