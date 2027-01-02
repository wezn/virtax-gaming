"""Invite-only player identities, server sessions and devices for the player server.

The owner's private bookmark and optional Tailscale route never use this store.
A player identity is the provider's issuer and subject, bound once to a stable
internal ID by redeeming a single-use invite. Session cookies hold only a random
token. The database keeps its SHA-256 digest.
"""

import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
import time
from contextlib import ExitStack, closing, contextmanager, nullcontext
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
ACCESS_LONGEST = 365 * DAY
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
CREATE TABLE IF NOT EXISTS pending_removals (
    player TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS invite_terms (
    invite TEXT PRIMARY KEY REFERENCES invites(id) ON DELETE CASCADE,
    access_seconds INTEGER,
    quota INTEGER
);
CREATE TABLE IF NOT EXISTS player_terms (
    player TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    expires INTEGER,
    quota INTEGER
);
CREATE VIEW IF NOT EXISTS player_access AS
    SELECT users.*, t.expires, t.quota FROM users LEFT JOIN player_terms t ON users.id = t.player;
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


ACTIVE = "revoked IS NULL AND (expires IS NULL OR expires > ?)"


def check_terms(access=None, quota=None):
    if access is not None and (type(access) is not int or not MINUTE <= access <= ACCESS_LONGEST):
        raise ValueError("Player access can last from one minute to 365 days.")
    if quota is not None and (type(quota) is not int or not 0 <= quota <= 8):
        raise ValueError("Choose a player VM limit from 0 to 8.")


class AccessDenied(Exception):
    """A user-facing reason that never names an account, invite or token."""


class SessionEnded(AccessDenied):
    """The session that started an account switch has already ended."""


class AlreadyEnrolled(AccessDenied):
    """A known identity was selected while accepting a new invitation."""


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
    quota: int | None = None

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
    rotation_due: bool = False

    def recent(self, now):
        return not self.native and 0 < self.auth_time <= now and now - self.auth_time <= REAUTHENTICATE


class Accounts:
    def __init__(self, path=DATABASE, *, clock=time.time, players=PLAYERS):
        self.path = Path(path)
        self.clock = clock
        self.players = Path(players)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Refuse a redirected database before modifying any permissions.
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
                raise PermissionError("Unsafe player database")
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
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

    def invite(self, games, *, name, role="player", lifetime=INVITE_DEFAULT, access=None, quota=None):
        """Return the one-time code. Only its digest is stored."""
        if role not in ROLES:
            raise ValueError("Unknown role.")
        check_terms(access, quota)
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
            if access is not None or quota is not None:
                db.execute("INSERT INTO invite_terms VALUES (?, ?, ?)", (key, access, quota))
        return f"{key}.{secret}"

    def check_invite(self, code, db=None):
        """Return the invite row for a valid, unredeemed and unexpired code."""
        match = INVITE.fullmatch(code) if isinstance(code, str) else None
        if not match:
            raise AccessDenied("This invite link is incomplete. Ask for a new one.")
        key, secret = match.groups()
        with self.connect() if db is None else nullcontext(db) as conn:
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
            rows = db.execute(
                "SELECT invites.*, t.access_seconds, t.quota FROM invites"
                " LEFT JOIN invite_terms t ON invites.id = t.invite ORDER BY created"
            ).fetchall()
        now = self.now()
        return [
            {
                "id": row["id"],
                "label": row["label"],
                "role": row["role"],
                "games": json.loads(row["games"]),
                "expires": row["expires"],
                "access_seconds": row["access_seconds"],
                "quota": row["quota"],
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
        return User(row["id"], row["label"], row["role"], tuple(json.loads(row["games"])), row["quota"])

    def user(self, user_id):
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM player_access WHERE id = ? AND " + ACTIVE, (user_id, self.now())
            ).fetchone()
        return self._user(row) if row else None

    def users(self):
        now = self.now()
        with self.connect() as db:
            rows = db.execute("SELECT * FROM player_access ORDER BY created").fetchall()
            active = {
                row["user_id"]: row["n"]
                for row in db.execute(
                    "SELECT user_id, COUNT(*) AS n FROM sessions WHERE revoked IS NULL"
                    " AND absolute > ? AND seen > CASE remember WHEN 1 THEN ? ELSE ? END GROUP BY user_id",
                    (now, now - REMEMBERED["idle"], now - TEMPORARY["idle"]),
                )
            }
        return [
            {
                "id": row["id"],
                "label": row["label"],
                "role": row["role"],
                "games": json.loads(row["games"]),
                "revoked": row["revoked"] is not None,
                "expires": row["expires"],
                "quota": row["quota"],
                "expired": row["expires"] is not None and row["expires"] <= now,
                "devices": (
                    active.get(row["id"], 0)
                    if row["revoked"] is None and (row["expires"] is None or row["expires"] > now)
                    else 0
                ),
            }
            for row in rows
        ]

    def sign_in(self, issuer, subject, *, invite=None):
        """Map a verified provider identity to a player, redeeming an invite once."""
        with self._signing_in(issuer, subject, invite) as (_, user):
            return user

    def browser_sign_in(self, issuer, subject, *, invite, previous, remember, auth_time, agent):
        """Redeem, switch and issue the browser cookie in one transaction."""
        with self._signing_in(issuer, subject, invite) as (db, user):
            if previous is not None:
                current = self.session_user(previous.id, db=db)
                if not current or current.id != previous.user.id or previous.native:
                    raise SessionEnded("The original sign-in ended.")
                db.execute("UPDATE sessions SET revoked = ? WHERE id = ?", (self.now(), previous.id))
            return self.start_session(user, remember=remember, auth_time=auth_time, agent=agent, db=db)

    @contextmanager
    def _signing_in(self, issuer, subject, invite):
        if not issuer or not subject or not isinstance(issuer, str) or not isinstance(subject, str):
            raise AccessDenied("The sign-in provider did not identify the account.")
        # Keep the new directory pinned until after the database has closed.
        with ExitStack() as setup, self.transaction() as db:
            now = self.now()
            row = db.execute(
                "SELECT u.* FROM identities JOIN player_access u ON u.id = identities.user_id"
                " WHERE issuer = ? AND subject = ?",
                (issuer, subject),
            ).fetchone()
            if row:
                if row["revoked"] is not None or (row["expires"] is not None and now >= row["expires"]):
                    raise AccessDenied("This account no longer has access.")
                # Opening someone else's invitation must not silently
                # enter the library of a previously enrolled identity.
                if invite is not None:
                    raise AlreadyEnrolled("This account is already registered.")
                yield db, self._user(row)
                return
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
            db.execute(
                "INSERT INTO player_terms SELECT ?, ? + access_seconds, quota"
                " FROM invite_terms WHERE invite = ?",
                (user_id, now, ticket["id"]),
            )
            row = db.execute("SELECT * FROM player_access WHERE id = ?", (user_id,)).fetchone()
            user = self._user(row)
            yield db, user
            # All session writes succeeded. Provision last, still before
            # commit, so a failed setup leaves the invitation unspent.
            setup.enter_context(self._new_storage(user))
            self.storage(user.id)  # Check it through the ordinary reopen path.

    @contextmanager
    def _new_storage(self, user):
        with identity.creating(self.players, user.contract()) as discard:
            try:
                yield
            except BaseException:
                # The database transaction has already exited. A lost reply
                # after a successful commit must never delete a live identity.
                with self.connect() as db:
                    if not db.execute("SELECT 1 FROM users WHERE id = ?", (user.id,)).fetchone():
                        discard()
                raise

    def storage(self, user_id):
        """Open only the intended private namespace. Never repair a link."""
        folder = self.players / identity.check(user_id)
        with identity.locked(folder, user_id) as (_, fd):
            identity.contract_at(fd, user_id)
        return folder

    def grant(self, user_id, games):
        with self.transaction() as db:
            changed = db.execute(
                "UPDATE users SET games = ? WHERE id = ? AND id IN "
                "(SELECT id FROM player_access WHERE " + ACTIVE + ")",
                (json.dumps(games_list(games)), user_id, self.now()),
            ).rowcount
        return bool(changed)

    def set_quota(self, user_id, quota):
        check_terms(quota=quota)
        with self.transaction() as db:
            return bool(
                db.execute(
                    "INSERT INTO player_terms(player, quota)"
                    " SELECT id, ? FROM player_access WHERE id = ? AND "
                    + ACTIVE
                    + " ON CONFLICT(player) DO UPDATE SET quota = excluded.quota",
                    (quota, user_id, self.now()),
                ).rowcount
            )

    def expire(self, user_id, access):
        check_terms(access)
        now = self.now()
        with self.transaction() as db:
            return bool(
                db.execute(
                    "INSERT INTO player_terms(player, expires)"
                    " SELECT id, ? FROM player_access WHERE id = ? AND "
                    + ACTIVE
                    + " ON CONFLICT(player) DO UPDATE SET expires = excluded.expires",
                    (now + access, user_id, now),
                ).rowcount
            )

    def revoke_user(self, user_id):
        """Ensure a known account is revoked, preserving the first revocation on retry."""
        now = self.now()
        with self.transaction() as db:
            known = db.execute(
                "UPDATE users SET revoked = COALESCE(revoked, ?) WHERE id = ?", (now, user_id)
            ).rowcount
            db.execute(
                "UPDATE sessions SET revoked = ? WHERE user_id = ? AND revoked IS NULL", (now, user_id)
            )
        return bool(known)

    # Sessions ----------------------------------------------------------------

    def start_session(self, user, *, remember, auth_time, agent="", db=None):
        limits = REMEMBERED if remember else TEMPORARY
        token = secrets.token_urlsafe(32)
        session_id = secrets.token_hex(8)
        csrf = secrets.token_urlsafe(24)
        with self.transaction() if db is None else nullcontext(db) as db:
            now = self.now()
            access = db.execute(
                "SELECT * FROM player_access WHERE id = ? AND " + ACTIVE, (user.id, now)
            ).fetchone()
            if not access:
                raise AccessDenied("This account no longer has access.")
            user = self._user(access)
            expires = min(now + limits["absolute"], access["expires"] or now + limits["absolute"])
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
        return token, Session(session_id, user, bool(remember), csrf, min(int(auth_time), now), expires)

    def resolve(self, token, *, touch=True, rotate=True, native_origin=None, csrf=None):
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
                "SELECT sessions.*, u.label, u.role, u.games, u.quota, u.expires, u.revoked AS user_revoked"
                " FROM sessions JOIN player_access u ON u.id = sessions.user_id"
                " LEFT JOIN native_devices n ON n.session = sessions.id WHERE " + clause,
                params,
            ).fetchone()
            if not row or row["revoked"] is not None or row["user_revoked"] is not None:
                return None
            limits = REMEMBERED if row["remember"] else TEMPORARY
            expires = min(row["absolute"], row["expires"] or row["absolute"])
            if now >= expires or now >= row["seen"] + limits["idle"]:
                db.execute("UPDATE sessions SET revoked = ? WHERE id = ?", (now, row["id"]))
                return None
            # Check the page before touching the cookie's session. A stale
            # tab must not rotate a new player's cookie and lose the reply.
            if csrf is not None and (not csrf.isascii() or not secrets.compare_digest(csrf, row["csrf"])):
                raise AccessDenied("The sign-in has changed.")
            replacement = None
            current = secrets.compare_digest(row["digest"], hashed)
            due = not native and current and now - row["rotated"] >= ROTATE_AFTER
            if rotate and due:
                replacement = secrets.token_urlsafe(32)
                db.execute(
                    "UPDATE sessions SET digest = ?, previous = ?, previous_until = ?, rotated = ?, seen = ?"
                    " WHERE id = ?",
                    (digest(replacement), hashed, now + ROTATION_GRACE, now, now, row["id"]),
                )
            elif touch and now - row["seen"] >= SEEN_RESOLUTION:
                db.execute("UPDATE sessions SET seen = ? WHERE id = ?", (now, row["id"]))
        user = User(
            row["user_id"], row["label"], row["role"], tuple(json.loads(row["games"])), row["quota"]
        )
        return Session(
            row["id"],
            user,
            bool(row["remember"]),
            row["csrf"],
            row["auth_time"],
            expires,
            replacement,
            native,
            due and not rotate,
        )

    def session_user(self, session_id, *, db=None):
        """Read current grants and device validity together without extending the session."""
        now = self.now()
        with self.connect() if db is None else nullcontext(db) as db:
            row = db.execute(
                "SELECT u.* FROM sessions s JOIN player_access u ON u.id = s.user_id"
                " LEFT JOIN native_devices n ON n.session = s.id"
                " WHERE s.id = ? AND (n.session IS NULL OR n.access_until > ?)"
                " AND s.revoked IS NULL AND u.revoked IS NULL AND (u.expires IS NULL OR u.expires > ?)"
                " AND s.absolute > ? AND s.seen > CASE s.remember WHEN 1 THEN ? ELSE ? END",
                (session_id, now, now, now, now - REMEMBERED["idle"], now - TEMPORARY["idle"]),
            ).fetchone()
        return self._user(row) if row else None

    def alive(self, session_id):
        """Stream traffic never extends the absolute, grant or bearer limit."""
        return self.session_user(session_id) is not None

    def keep_alive(self, session_id):
        """Count a playing stream as use without reviving a lapsed session."""
        now = self.now()
        with self.transaction() as db:
            db.execute(
                "UPDATE sessions SET seen = ? WHERE id = ? AND revoked IS NULL"
                " AND absolute > ? AND seen > CASE remember WHEN 1 THEN ? ELSE ? END",
                (now, session_id, now, now - REMEMBERED["idle"], now - TEMPORARY["idle"]),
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
                "SELECT s.id, s.remember, s.device, s.created, s.seen,"
                " MIN(s.absolute, COALESCE(u.expires, s.absolute)) AS absolute FROM sessions s"
                " JOIN player_access u ON u.id = s.user_id"
                " WHERE s.user_id = ? AND s.revoked IS NULL AND s.absolute > ? AND u.revoked IS NULL"
                " AND (u.expires IS NULL OR u.expires > ?) ORDER BY s.created",
                (user_id, now, now),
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

    def grants(self):
        """An empty set means removed. Unknown IDs are outside this store."""
        now = self.now()
        with self.connect() as db:
            return {
                row["id"]: frozenset(json.loads(row["games"])) if row["active"] else frozenset()
                for row in db.execute(
                    "SELECT id, games, " + ACTIVE + " AS active FROM player_access", (now,)
                )
            }
