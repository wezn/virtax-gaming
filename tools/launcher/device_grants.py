"""Authlib device authorization for one public, play-only native client.

One SQLite write transaction covers each decision or token exchange. Only
digests of codes and tokens cross that boundary. A grant has its own session,
so existing lost-device, sign-out, expiry and stream checks apply unchanged.
"""

import re
import secrets
from dataclasses import dataclass
from urllib.parse import parse_qsl

from aiohttp import web
from authlib.oauth2 import rfc6749 as oauth
from authlib.oauth2 import rfc8628 as device
from authlib.oauth2.rfc6749.requests import BasicOAuth2Payload

from tools.launcher.accounts import MINUTE, REMEMBERED, TEMPORARY, digest

CLIENT = "virtax-native"
SCOPE = "play"
AUTHORIZE = "/oauth/device_authorization"
TOKEN = "/oauth/token"
ACCESS_SECONDS = 10 * MINUTE
MAX_PENDING = 64
MAX_ATTEMPTS = 8
MAX_DEVICES = 12
# A token every five minutes for the full 30 days takes 8,640 entries.
MAX_ROTATIONS = 10_000
CODE = re.compile("[BCDFGHJKLMNPQRSTVWXZ]{4}-[BCDFGHJKLMNPQRSTVWXZ]{4}")
BEARER = re.compile(r"Bearer ([A-Za-z0-9_-]{43})", re.ASCII | re.IGNORECASE)


class Client(oauth.ClientMixin):
    def get_client_id(self):
        return CLIENT

    def get_allowed_scope(self, scope):
        return SCOPE if scope in (None, SCOPE) else None

    def check_endpoint_auth_method(self, method, endpoint):
        return method == "none" and endpoint in ("token", "device_authorization")

    def check_grant_type(self, grant_type):
        return grant_type in (device.DEVICE_CODE_GRANT_TYPE, "refresh_token")


class Request(oauth.OAuth2Request):
    def __init__(self, uri, fields):
        super().__init__("POST", uri)
        self.payload = BasicOAuth2Payload(fields)

    @property
    def form(self):
        return self.payload.data


class Authorization(device.DeviceAuthorizationEndpoint):
    CLIENT_AUTH_METHODS = ("none",)
    EXPIRES_IN = 5 * MINUTE

    def create_endpoint_response(self, request):
        remember = request.form.get("remember", "true")
        if remember not in ("true", "false"):
            raise oauth.InvalidRequestError()
        self.remember = remember == "true"
        return super().create_endpoint_response(request)

    def get_verification_uri(self):
        return self.server.origin + "/account"

    def save_device_credential(self, client_id, scope, data):
        # Never send a user code in a URL, even a short-lived one.
        data.pop("verification_uri_complete", None)
        db, now = self.server.db, self.server.now
        db.execute("DELETE FROM pairing WHERE expires <= ?", (now,))
        if db.execute("SELECT COUNT(*) FROM pairing").fetchone()[0] >= MAX_PENDING:
            raise oauth.InvalidRequestError(status_code=429)
        changed = db.execute(
            "INSERT OR IGNORE INTO pairing(device, code, origin, remember, expires, interval, next_poll)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                digest(data["device_code"]),
                digest(data["user_code"]),
                self.server.origin,
                self.remember,
                now + self.EXPIRES_IN,
                self.INTERVAL,
                now + self.INTERVAL,
            ),
        )
        if not changed.rowcount:
            raise oauth.InvalidRequestError(status_code=503)


class Pending(device.DeviceCredentialDict):
    def is_expired(self):
        return self["expires"] <= self["now"]


class Exchange(device.DeviceCodeGrant):
    TOKEN_ENDPOINT_AUTH_METHODS = ("none",)

    def query_device_credential(self, device_code):
        row = self.server.db.execute(
            "SELECT * FROM pairing WHERE device = ? AND origin = ?",
            (digest(device_code), self.server.origin),
        ).fetchone()
        if row:
            return Pending(row, user_code=row["code"], client_id=CLIENT, scope=SCOPE, now=self.server.now)

    def query_user_grant(self, user_code):
        row = self.server.db.execute(
            "SELECT p.approved, s.user_id, s.revoked, s.absolute, s.seen, s.remember,"
            " u.expires, u.revoked AS removed FROM pairing p LEFT JOIN sessions s ON p.approver = s.id"
            " LEFT JOIN player_access u ON u.id = s.user_id WHERE p.code = ?",
            (user_code,),
        ).fetchone()
        if row["approved"] is None:
            return None
        idle = (REMEMBERED if row["remember"] else TEMPORARY)["idle"]
        if (
            not row["approved"]
            or not row["user_id"]
            or row["revoked"] is not None
            or row["removed"] is not None
            or (row["expires"] is not None and self.server.now >= row["expires"])
            or self.server.now >= min(row["absolute"], row["seen"] + idle)
        ):
            self.server.db.execute("DELETE FROM pairing WHERE code = ?", (user_code,))
            raise oauth.AccessDeniedError()
        return row["user_id"], True

    def should_slow_down(self, credential):
        now = self.server.now
        early = credential["next_poll"] > now
        interval = credential["interval"] + (5 if early else 0)
        self.server.db.execute(
            "UPDATE pairing SET interval = ?, next_poll = ? WHERE device = ?",
            (interval, now + interval, credential["device"]),
        )
        return early

    def delete_device_credential(self, credential):
        if not self.server.db.execute(
            "DELETE FROM pairing WHERE device = ? AND approved = 1", (credential["device"],)
        ).rowcount:
            raise oauth.InvalidGrantError()


@dataclass(frozen=True, repr=False)
class Refresh:
    session: str
    user: str
    absolute: int

    def check_client(self, client):
        return client.get_client_id() == CLIENT

    def get_scope(self):
        return SCOPE


class Renewal(oauth.RefreshTokenGrant):
    TOKEN_ENDPOINT_AUTH_METHODS = ("none",)
    INCLUDE_NEW_REFRESH_TOKEN = True

    def authenticate_refresh_token(self, refresh_token):
        row = self.server.db.execute(
            "SELECT s.id, s.user_id, MIN(s.absolute, COALESCE(u.expires, s.absolute)) AS absolute"
            " FROM refreshes r JOIN native_devices n ON n.session = r.session"
            " JOIN sessions s ON s.id = n.session JOIN player_access u ON u.id = s.user_id"
            " WHERE r.digest = ? AND r.used IS NULL AND n.origin = ? AND s.revoked IS NULL"
            " AND n.rotations < ?"
            " AND u.revoked IS NULL AND (u.expires IS NULL OR u.expires > ?) AND s.absolute > ?"
            " AND s.seen > CASE s.remember WHEN 1 THEN ? ELSE ? END",
            (
                digest(refresh_token),
                self.server.origin,
                MAX_ROTATIONS,
                self.server.now,
                self.server.now,
                self.server.now - REMEMBERED["idle"],
                self.server.now - TEMPORARY["idle"],
            ),
        ).fetchone()
        if row:
            return Refresh(row["id"], row["user_id"], row["absolute"])

    def authenticate_user(self, refresh_token):
        return refresh_token.user

    def revoke_old_credential(self, refresh_token):
        if not self.server.db.execute(
            "UPDATE refreshes SET used = ? WHERE digest = ? AND session = ? AND used IS NULL",
            (self.server.now, digest(self.request.form["refresh_token"]), refresh_token.session),
        ).rowcount:
            raise oauth.InvalidGrantError()

    def revoke_refresh_token_tokens(self, refresh_token, client):
        # Keep spent digests for the grant's lifetime. A replay invalidates
        # even a later generation, but never a sibling device.
        self.server.db.execute(
            "UPDATE sessions SET revoked = ? WHERE revoked IS NULL AND id IN"
            " (SELECT r.session FROM refreshes r JOIN native_devices n ON n.session = r.session"
            " WHERE r.digest = ? AND n.origin = ?)",
            (self.server.now, digest(refresh_token), self.server.origin),
        )


class Tokens(dict):
    # Authlib's grant debug logging uses repr(token).
    def __repr__(self):
        return "<private device tokens>"


class Server(oauth.AuthorizationServer):
    def __init__(self, origin, db, now):
        super().__init__([SCOPE])
        self.origin, self.db, self.now = origin, db, now

    def query_client(self, client_id):
        if client_id == CLIENT:
            return Client()

    def send_signal(self, *args, **kwargs):
        pass

    def generate_token(self, *, request, scope, **kwargs):
        duration = ACCESS_SECONDS
        if request.refresh_token:
            duration = min(duration, request.refresh_token.absolute - self.now)
        else:
            expires = self.db.execute(
                "SELECT expires FROM player_access WHERE id = ?", (request.user,)
            ).fetchone()[0]
            if expires is not None:
                duration = min(duration, expires - self.now)
        return Tokens(
            token_type="Bearer",
            scope=scope,
            expires_in=duration,
            access_token=secrets.token_urlsafe(32),
            refresh_token=secrets.token_urlsafe(32),
        )

    def save_token(self, token, request):
        now = self.now
        access = digest(token["access_token"])
        expires = now + token["expires_in"]
        if request.refresh_token:
            sid = request.refresh_token.session
            self.db.execute("UPDATE sessions SET seen = ?, rotated = ? WHERE id = ?", (now, now, sid))
            self.db.execute(
                "UPDATE native_devices SET access = ?, access_until = ?, rotations = rotations + 1 WHERE session = ?",
                (access, expires, sid),
            )
        else:
            count = self.db.execute(
                "SELECT COUNT(*) FROM native_devices n JOIN sessions s ON s.id = n.session"
                " WHERE user_id = ? AND revoked IS NULL AND absolute > ?"
                " AND seen > CASE remember WHEN 1 THEN ? ELSE ? END",
                (request.user, now, now - REMEMBERED["idle"], now - TEMPORARY["idle"]),
            ).fetchone()[0]
            if count >= MAX_DEVICES:
                raise oauth.AccessDeniedError()
            remember = request.credential["remember"]
            limits = REMEMBERED if remember else TEMPORARY
            sid = secrets.token_hex(8)
            # The browser cookie digest column cannot be NULL. No cookie
            # exists for this row, even if an older server opens this store.
            self.db.execute(
                "INSERT INTO sessions(id, digest, user_id, remember, device, csrf, created, rotated,"
                " seen, auth_time, absolute) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
                (
                    sid,
                    secrets.token_bytes(32),
                    request.user,
                    remember,
                    f"Virtax desktop · {sid[-4:]}",
                    secrets.token_urlsafe(24),
                    now,
                    now,
                    now,
                    now + limits["absolute"],
                ),
            )
            self.db.execute(
                "INSERT INTO native_devices(session, origin, access, access_until) VALUES (?, ?, ?, ?)",
                (sid, self.origin, access, expires),
            )
        self.db.execute(
            "INSERT INTO refreshes(digest, session) VALUES (?, ?)", (digest(token["refresh_token"]), sid)
        )

    def handle(self, path, fields):
        request = Request(self.origin + path, fields)
        if path == AUTHORIZE:
            if fields.keys() - {"client_id", "scope", "remember"}:
                raise oauth.InvalidRequestError()
            return Authorization(self).create_endpoint_response(request)
        if request.payload.grant_type == device.DEVICE_CODE_GRANT_TYPE:
            allowed = {"grant_type", "client_id", "device_code"}
            grant = Exchange(request, self)
        elif request.payload.grant_type == "refresh_token":
            allowed = {"grant_type", "client_id", "refresh_token", "scope"}
            grant = Renewal(request, self)
        else:
            raise oauth.UnsupportedGrantTypeError(request.payload.grant_type)
        if fields.keys() - allowed:
            raise oauth.InvalidRequestError()
        if "scope" in fields and fields["scope"] != SCOPE:
            raise oauth.InvalidScopeError()
        grant.validate_token_request()
        return grant.create_token_response()


async def exchange(request, accounts, origin):
    if request.content_type != "application/x-www-form-urlencoded" or request.query_string:
        raise web.HTTPBadRequest()
    try:
        pairs = parse_qsl(
            (await request.read()).decode("ascii"),
            keep_blank_values=True,
            strict_parsing=True,
            errors="strict",
            max_num_fields=5,
        )
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError
    except ValueError:
        return web.json_response({"error": "invalid_request"}, status=400)
    with accounts.transaction() as db:
        try:
            reply = Server(origin, db, accounts.now()).handle(request.path, fields)
        except oauth.OAuth2Error as exc:
            # Poll backoff and replay revocation must commit even on denial.
            return web.json_response({"error": exc.error}, status=exc.status_code)
        return web.json_response(reply.body, status=reply.status_code, headers={"Pragma": "no-cache"})


def decide(accounts, session, origin, code, approve):
    """Consent is available only in a recently verified browser session."""
    with accounts.transaction() as db:
        now = accounts.now()
        browser = (
            session.recent(now)
            and db.execute(
                "SELECT u.expires FROM sessions s JOIN player_access u ON s.user_id = u.id"
                " WHERE s.id = ? AND s.user_id = ? AND s.revoked IS NULL AND u.revoked IS NULL"
                " AND (u.expires IS NULL OR u.expires > ?) AND s.absolute > ?"
                " AND s.seen > CASE s.remember WHEN 1 THEN ? ELSE ? END"
                " AND s.id NOT IN (SELECT session FROM native_devices)",
                (session.id, session.user.id, now, now, now - REMEMBERED["idle"], now - TEMPORARY["idle"]),
            ).fetchone()
        )
        if not browser:
            return web.json_response({"reauth": True, "error": "Confirm your sign-in first."}, status=401)
        db.execute("DELETE FROM pairing_attempts WHERE started <= ?", (now - MINUTE,))
        attempts = db.execute(
            "INSERT INTO pairing_attempts(user_id, started, attempts) VALUES (?, ?, 1)"
            " ON CONFLICT(user_id) DO UPDATE SET attempts = attempts + 1 RETURNING attempts",
            (session.user.id, now),
        ).fetchone()[0]
        if attempts > MAX_ATTEMPTS:
            return web.json_response({"error": "Wait a minute before trying again."}, status=429)
        row = (
            CODE.fullmatch(code)
            and db.execute(
                "SELECT remember FROM pairing WHERE code = ? AND origin = ?"
                " AND approved IS NULL AND expires > ?",
                (digest(code), origin, now),
            ).fetchone()
        )
        if not row:
            return web.json_response({"error": "Check the code or request a new one."}, status=400)
        if approve is None:
            # The approving browser and new desktop have independent limits.
            # Only the player's current deadline can shorten both.
            result = {"remember": bool(row["remember"]), "scope": SCOPE}
            limits = REMEMBERED if row["remember"] else TEMPORARY
            if browser["expires"] is not None and browser["expires"] < now + limits["absolute"]:
                result["access_until"] = browser["expires"]
            return web.json_response(result)
        db.execute(
            "UPDATE pairing SET approver = ?, approved = ? WHERE code = ?",
            (session.id, approve, digest(code)),
        )
    return web.json_response({"ok": True})
