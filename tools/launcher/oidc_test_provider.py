"""A loopback-only OpenID provider and TLS certificates for offline account tests.

Never use this module to sign in real players. It knows a fixed set of test
accounts, keeps everything in memory and refuses non-loopback addresses.
"""

import datetime
import html
import ipaddress
import secrets
import ssl
import time
from pathlib import Path
from urllib.parse import urlencode

from aiohttp import BasicAuth, web
from authlib.oauth2.rfc7636.challenge import compare_s256_code_challenge
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from joserfc import jwt
from joserfc.jwk import KeySet, RSAKey

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def certificates(folder, names=("localhost", "127.0.0.1")):
    """Write a throwaway CA and a loopback server certificate. Returns (ca, cert, key) paths."""
    folder = Path(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    now = datetime.datetime.now(datetime.UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Virtax account test CA")])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=2))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .add_extension(
            x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True
        )
        .sign(ca_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    alt = [
        x509.IPAddress(ipaddress.ip_address(n)) if n[0].isdigit() or ":" in n else x509.DNSName(n)
        for n in names
    ]
    leaf = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])]))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=2))
        .add_extension(x509.SubjectAlternativeName(alt), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    paths = folder / "ca.pem", folder / "server.pem", folder / "server.key"
    paths[0].write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    paths[1].write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    paths[2].write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    paths[2].chmod(0o600)
    return paths


def server_context(cert, key):
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(cert, key)
    return context


class LocalProvider:
    """A minimal OpenID provider. Each account is a fixed subject chosen on a page."""

    def __init__(self, issuer, clients, accounts):
        host = issuer.split("://", 1)[1].split("/", 1)[0].rsplit(":", 1)[0].strip("[]")
        if host not in LOOPBACK:
            raise ValueError("The test provider only runs on loopback")
        self.issuer = issuer
        # client_id -> {"secret": str | None, "redirect": str}
        self.clients = clients
        # name -> subject
        self.accounts = accounts
        self.key = RSAKey.generate_key(2048, parameters={"kid": secrets.token_hex(4), "use": "sig"})
        self.requests = {}
        self.codes = {}
        self.issued = []
        # Simulate a cached provider login, or omit the signed time with None.
        self.authentication_age = 0
        self.unavailable = None

    def application(self):
        app = web.Application()
        app.router.add_get("/.well-known/openid-configuration", self.metadata)
        app.router.add_get("/jwks", self.jwks)
        app.router.add_get("/authorize", self.authorize)
        app.router.add_get("/approve", self.approve)
        app.router.add_post("/token", self.token)
        return app

    async def metadata(self, request):
        if self.unavailable == "metadata":
            raise web.HTTPServiceUnavailable()
        return web.json_response(
            {
                "issuer": self.issuer,
                "authorization_endpoint": self.issuer + "/authorize",
                "token_endpoint": self.issuer + "/token",
                "jwks_uri": self.issuer + "/jwks",
                "response_types_supported": ["code"],
                "subject_types_supported": ["public"],
                "id_token_signing_alg_values_supported": ["RS256"],
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["client_secret_basic", "none"],
            }
        )

    async def jwks(self, request):
        if self.unavailable == "jwks":
            raise web.HTTPServiceUnavailable()
        return web.json_response(KeySet([self.key]).as_dict(private=False))

    async def authorize(self, request):
        q = request.query
        client = self.clients.get(q.get("client_id"))
        if not client or q.get("redirect_uri") != client["redirect"]:
            return web.Response(status=400, text="Unknown client or redirect URI")
        if (
            q.get("response_type") != "code"
            or q.get("code_challenge_method") != "S256"
            or not q.get("code_challenge")
            or not q.get("state")
            or not q.get("nonce")
            or "openid" not in q.get("scope", "").split()
        ):
            return web.Response(status=400, text="Expected a code flow with PKCE, state and nonce")
        rid = secrets.token_urlsafe(12)
        self.requests[rid] = dict(q)
        buttons = "".join(
            f'<p><a id="as-{html.escape(name)}" href="/approve?{urlencode({"r": rid, "a": name})}">'
            f"Continue as {html.escape(name)}</a></p>"
            for name in self.accounts
        )
        cancel = f'<p><a id="cancel" href="/approve?{urlencode({"r": rid, "a": ""})}">Cancel</a></p>'
        return web.Response(
            text=f"<!doctype html><title>Test provider</title><h1>Test sign-in</h1>{buttons}{cancel}",
            content_type="text/html",
        )

    async def approve(self, request):
        pending = self.requests.pop(request.query.get("r", ""), None)
        if not pending:
            return web.Response(status=400, text="Expired request")
        name = request.query.get("a", "")
        redirect = pending["redirect_uri"]
        if name not in self.accounts:
            raise web.HTTPFound(
                f"{redirect}?{urlencode({'error': 'access_denied', 'state': pending['state']})}"
            )
        code = secrets.token_urlsafe(24)
        self.codes[code] = {**pending, "sub": self.accounts[name], "name": name, "at": time.time()}
        raise web.HTTPFound(f"{redirect}?{urlencode({'code': code, 'state': pending['state']})}")

    async def token(self, request):
        if self.unavailable == "token":
            raise web.HTTPServiceUnavailable()
        form = await request.post()
        auth = request.headers.get("Authorization")
        if auth:
            basic = BasicAuth.decode(auth)
            client_id, secret = basic.login, basic.password
        else:
            client_id, secret = form.get("client_id"), None
        client = self.clients.get(client_id)
        if not client or (client["secret"] or None) != (secret or None):
            return web.json_response({"error": "invalid_client"}, status=401)
        grant = self.codes.pop(form.get("code", ""), None)
        if (
            form.get("grant_type") != "authorization_code"
            or not grant
            or grant["client_id"] != client_id
            or grant["redirect_uri"] != form.get("redirect_uri")
            or time.time() - grant["at"] > 60
            or not compare_s256_code_challenge(form.get("code_verifier", ""), grant["code_challenge"])
        ):
            return web.json_response({"error": "invalid_grant"}, status=400)
        now = int(time.time())
        claims = {
            "iss": self.issuer,
            "sub": grant["sub"],
            "aud": client_id,
            "iat": now,
            "exp": now + 300,
            "nonce": grant["nonce"],
            "name": grant["name"],
        }
        if self.authentication_age is not None:
            claims["auth_time"] = int(grant["at"]) - self.authentication_age
        self.issued.append(claims)
        id_token = jwt.encode({"alg": "RS256", "kid": self.key.kid}, claims, self.key)
        return web.json_response(
            {
                "access_token": secrets.token_urlsafe(16),
                "token_type": "Bearer",
                "expires_in": 300,
                "id_token": id_token,
            },
            headers={"Cache-Control": "no-store"},
        )
