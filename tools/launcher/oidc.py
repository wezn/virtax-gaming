"""OpenID Connect sign-in for player accounts, using Authlib's maintained client.

Only the authorization code flow with PKCE (S256), a nonce and an exact
redirect URI is supported. The server keeps each pending sign-in in memory,
bound to a short-lived HttpOnly cookie, so a code from another browser is useless.
"""

import secrets
import ssl
import time
from dataclasses import dataclass

from authlib.integrations.base_client import BaseApp
from authlib.integrations.base_client.async_app import AsyncOAuth2Mixin
from authlib.integrations.base_client.async_openid import AsyncOpenIDMixin
from authlib.integrations.base_client.errors import OAuthError
from authlib.integrations.httpx_client import AsyncOAuth2Client
from httpx2 import HTTPError
from joserfc.errors import JoseError

PENDING_SECONDS = 10 * 60
PENDING_LIMIT = 256


class ProviderError(Exception):
    """The provider refused or returned something we could not verify."""


class _Client(AsyncOAuth2Mixin, AsyncOpenIDMixin, BaseApp):
    client_cls = AsyncOAuth2Client


@dataclass(repr=False)
class Pending:
    binding: str
    verifier: str
    nonce: str
    started: float
    remember: bool
    invite: str | None = None
    previous: str | None = None
    reauth: bool = False
    account: bool = False


class Provider:
    def __init__(
        self, issuer, client_id, redirect_uri, *, client_secret=None, ca_file=None, clock=time.time
    ):
        if not issuer.startswith("https://"):
            raise ValueError("The sign-in provider must use HTTPS.")
        if not redirect_uri.startswith("https://"):
            raise ValueError("The player address must use HTTPS.")
        self.issuer = issuer
        self.redirect_uri = redirect_uri
        self.clock = clock
        verify = ssl.create_default_context(cafile=ca_file) if ca_file else True
        self.client = _Client(
            None,
            client_id=client_id,
            client_secret=client_secret,
            server_metadata_url=issuer.rstrip("/") + "/.well-known/openid-configuration",
            issuer=issuer,
            client_kwargs={
                "scope": "openid",
                "code_challenge_method": "S256",
                "token_endpoint_auth_method": "client_secret_basic" if client_secret else "none",
                "verify": verify,
                "timeout": 10,
                "follow_redirects": False,
            },
        )
        self.pending = {}

    def _expire(self):
        now = self.clock()
        for state in [s for s, p in self.pending.items() if now - p.started > PENDING_SECONDS]:
            del self.pending[state]

    async def begin(
        self, *, remember, invite=None, previous=None, reauth=False, account=False, choose=False
    ):
        """Return the provider URL and a binding value for the browser's login cookie."""
        self._expire()
        if len(self.pending) >= PENDING_LIMIT:
            raise ProviderError("Too many sign-ins are in progress. Try again in a few minutes.")
        # Virtax sign-out cannot end a provider's own session. Ask the
        # provider to authenticate the person present, including when
        # choosing an account. A valid trusted cookie skips this flow.
        prompt = "select_account" if choose or invite is not None else "login"
        try:
            start = await self.client.create_authorization_url(self.redirect_uri, prompt=prompt, max_age=0)
        except (OAuthError, HTTPError, OSError, ValueError, RuntimeError) as exc:
            raise ProviderError("The sign-in provider is unavailable. Try again later.") from exc
        binding = secrets.token_urlsafe(32)
        self.pending[start["state"]] = Pending(
            binding,
            start["code_verifier"],
            start["nonce"],
            self.clock(),
            remember,
            invite=invite,
            previous=previous,
            reauth=reauth,
            account=account,
        )
        return start["url"], binding

    async def finish(self, state, code, binding):
        """Verify the callback and return the checked ID token claims with its pending sign-in."""
        pending = self.pending.pop(state, None) if isinstance(state, str) else None
        if (
            pending is None
            or not isinstance(binding, str)
            or not secrets.compare_digest(pending.binding.encode(), binding.encode())
            or self.clock() - pending.started > PENDING_SECONDS
        ):
            raise ProviderError("This sign-in expired or started in another browser. Try again.")
        if not isinstance(code, str) or not code:
            raise ProviderError("Sign-in was cancelled.")
        try:
            token = await self.client.fetch_access_token(
                redirect_uri=self.redirect_uri,
                code=code,
                code_verifier=pending.verifier,
            )
            if "id_token" not in token:
                raise ProviderError("The sign-in provider did not return an ID token.")
            claims = await self.client.parse_id_token(token, pending.nonce, leeway=60)
            metadata = await self.client.load_server_metadata()
        except ProviderError:
            raise
        except (OAuthError, JoseError, HTTPError, OSError, ValueError, KeyError, RuntimeError) as exc:
            raise ProviderError("The sign-in could not be verified. Try again.") from exc
        if not (
            claims.get("iss") == metadata.get("issuer") == self.issuer
            and isinstance(claims.get("sub"), str)
        ):
            raise ProviderError("The sign-in could not be verified. Try again.")
        now = int(self.clock())
        # OIDC Core §3.1.2.1 requires a signed auth_time for max_age.
        # A newly issued token can still describe a much earlier login.
        auth_time = claims.get("auth_time")
        if (
            type(auth_time) is not int
            or auth_time < int(pending.started)
            or not now - 120 <= auth_time <= now + 60
        ):
            raise ProviderError("The sign-in could not be verified. Try again.")
        return claims, pending
