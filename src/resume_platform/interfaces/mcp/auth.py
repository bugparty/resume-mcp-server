"""Single-password OAuth for the HTTP transport.

FastMCP serves the OAuth endpoints; this module adds the password page and
issues the credentials. Client registrations, codes and tokens are HMAC-signed
strings, so nothing is stored and logins survive restarts. The signing key
depends on the password: changing it signs every client out.

Because nothing is stored, a single token cannot be revoked, and "already
used" codes and refresh tokens are only remembered until the next restart.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import logging
import os
import secrets
import time
from typing import Any
from urllib.parse import urlencode, urlsplit

from fastmcp.server.auth import AccessToken, OAuthProvider
from mcp.server.auth.provider import (
    AuthorizationCode,
    AuthorizationParams,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.settings import ClientRegistrationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

logger = logging.getLogger(__name__)

ENV_NAMES = ("MCP_AUTH_BASE_URL", "MCP_AUTH_PASSWORD", "MCP_AUTH_SECRET")
MIN_PASSWORD_LENGTH = 8
MIN_SECRET_LENGTH = 32

LOGIN_REQUEST_SECONDS = 10 * 60
CODE_SECONDS = 5 * 60
ACCESS_TOKEN_SECONDS = 60 * 60
REFRESH_TOKEN_SECONDS = 30 * 24 * 60 * 60

# Failed passwords allowed within the window before the login page locks.
MAX_FAILURES = 5
FAILURE_WINDOW_SECONDS = 5 * 60

MAX_CLIENT_ID_LENGTH = 4000
CLIENT_FIELDS = {
    "redirect_uris",
    "token_endpoint_auth_method",
    "grant_types",
    "response_types",
    "scope",
    "client_name",
}

PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}
PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Resume MCP sign in</title>
<style>body{{font-family:system-ui,sans-serif;max-width:24rem;margin:3rem auto;
padding:0 1rem}}input,button{{font:inherit;width:100%;box-sizing:border-box;
padding:.6rem;margin-top:.6rem}}.error{{color:#b00020}}</style></head>
<body><h1>Resume MCP</h1>{body}</body></html>"""
FORM = """<p><strong>{client}</strong> asks for full access to your resumes.</p>
<p>After signing in you will be sent to <strong>{destination}</strong>.
Continue only if you started this from that application.</p>
{error}<form method="post" action="login">
<input type="hidden" name="request" value="{request}">
<input type="password" name="password" placeholder="Password"
 autocomplete="current-password" required autofocus>
<button type="submit">Sign in</button></form>"""


def _encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _page(body: str, status_code: int = 200) -> HTMLResponse:
    return HTMLResponse(PAGE.format(body=body), status_code, headers=PAGE_HEADERS)


def _message(text: str, status_code: int) -> HTMLResponse:
    return _page(f'<p class="error">{html.escape(text)}</p>', status_code)


class PasswordOAuthProvider(OAuthProvider):
    """OAuth authorization server whose only user knows one password."""

    def __init__(self, *, base_url: str, password: str, secret: str) -> None:
        super().__init__(
            base_url=base_url,
            client_registration_options=ClientRegistrationOptions(enabled=True),
        )
        self._password = password.encode()
        self._key = hmac.digest(secret.encode(), self._password, hashlib.sha256)
        self._used: dict[str, float] = {}  # signature -> expiry
        self._failures: list[float] = []

    # --- signed strings -------------------------------------------------------

    def _signature(self, purpose: str, body: str) -> str:
        message = f"{purpose}.{body}".encode()
        return _encode(hmac.digest(self._key, message, hashlib.sha256))

    def _sign(self, purpose: str, data: dict[str, Any], lifetime: int | None) -> str:
        payload = {**data, "nonce": secrets.token_urlsafe(8)}
        if lifetime is not None:
            payload["exp"] = int(time.time()) + lifetime
        body = _encode(json.dumps(payload, separators=(",", ":")).encode())
        return f"{body}.{self._signature(purpose, body)}"

    def _verify(self, purpose: str, value: str) -> dict[str, Any] | None:
        """Payload of ``value`` if we signed it for ``purpose`` and it is live."""
        body, _, signature = value.partition(".")
        expected = self._signature(purpose, body)
        if not hmac.compare_digest(signature.encode(), expected.encode()):
            return None
        payload = json.loads(_decode(body))
        if "exp" in payload and payload["exp"] < time.time():
            return None
        return payload

    def _consume(self, value: str, expires_at: float) -> bool:
        """Mark a one-time credential used; False if it already was."""
        now = time.time()
        self._used = {key: exp for key, exp in self._used.items() if exp >= now}
        key = value.rpartition(".")[2]
        if key in self._used:
            return False
        self._used[key] = expires_at
        return True

    # --- clients --------------------------------------------------------------

    def _client_secret(self, client_id: str) -> str:
        return hmac.new(
            self._key, f"client-secret.{client_id}".encode(), hashlib.sha256
        ).hexdigest()

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        data = client_info.model_dump(
            mode="json", include=CLIENT_FIELDS, exclude_none=True
        )
        client_id = self._sign("client", data, None)
        if len(client_id) > MAX_CLIENT_ID_LENGTH:
            raise RegistrationError(
                "invalid_client_metadata", "Client metadata is too large."
            )
        # The registration endpoint returns this same object to the client.
        client_info.client_id = client_id
        client_info.client_secret_expires_at = None
        if client_info.client_secret is not None:
            client_info.client_secret = self._client_secret(client_id)

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        data = self._verify("client", client_id)
        if data is None:
            return None
        data.pop("nonce")
        public = data.get("token_endpoint_auth_method") == "none"
        return OAuthClientInformationFull(
            **data,
            client_id=client_id,
            client_secret=None if public else self._client_secret(client_id),
        )

    # --- authorization --------------------------------------------------------

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        data = {
            "client_id": client.client_id,
            "client_name": client.client_name or "An application",
            "state": params.state,
            "scopes": params.scopes or [],
            "code_challenge": params.code_challenge,
            "redirect_uri": str(params.redirect_uri),
            "explicit": params.redirect_uri_provided_explicitly,
        }
        request = self._sign("login", data, LOGIN_REQUEST_SECONDS)
        base = str(self.base_url).rstrip("/")
        return f"{base}/login?{urlencode({'request': request})}"

    def _locked(self) -> bool:
        cutoff = time.time() - FAILURE_WINDOW_SECONDS
        self._failures = [at for at in self._failures if at > cutoff]
        return len(self._failures) >= MAX_FAILURES

    def _form(self, request: str, data: dict[str, Any], error: str = "") -> str:
        target = urlsplit(data["redirect_uri"])
        return FORM.format(
            client=html.escape(data["client_name"]),
            destination=html.escape(target.netloc or data["redirect_uri"]),
            error=f'<p class="error">{html.escape(error)}</p>' if error else "",
            request=html.escape(request),
        )

    async def login(self, http_request: Request) -> Response:
        """``GET`` shows the password form; ``POST`` checks it."""
        posted = http_request.method == "POST"
        fields = await http_request.form() if posted else http_request.query_params
        request = str(fields.get("request", ""))
        data = self._verify("login", request)
        if data is None:
            return _message(
                "This sign-in link is invalid or expired. Start again from "
                "your application.",
                400,
            )
        if not posted:
            return _page(self._form(request, data))
        if self._locked():
            return _message("Too many wrong passwords. Try again later.", 429)
        password = str(fields.get("password", "")).encode()
        if not hmac.compare_digest(password, self._password):
            self._failures.append(time.time())
            logger.warning("Rejected a wrong password on the login page")
            return _page(self._form(request, data, "Wrong password."), 401)

        self._failures.clear()
        grant = {
            key: data[key]
            for key in (
                "client_id",
                "scopes",
                "code_challenge",
                "redirect_uri",
                "explicit",
            )
        }
        code = self._sign("code", grant, CODE_SECONDS)
        target = construct_redirect_uri(
            data["redirect_uri"], code=code, state=data["state"]
        )
        return RedirectResponse(target, 303, headers={"Cache-Control": "no-store"})

    def get_routes(self, mcp_path: str | None = None) -> list[Route]:
        return [
            *super().get_routes(mcp_path),
            Route("/login", self.login, methods=["GET", "POST"]),
        ]

    # --- codes and tokens -----------------------------------------------------

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        data = self._verify("code", authorization_code)
        if data is None or data["client_id"] != client.client_id:
            return None
        return AuthorizationCode(
            code=authorization_code,
            client_id=data["client_id"],
            scopes=data["scopes"],
            expires_at=data["exp"],
            code_challenge=data["code_challenge"],
            redirect_uri=data["redirect_uri"],
            redirect_uri_provided_explicitly=data["explicit"],
        )

    def _issue(self, client_id: str, scopes: list[str]) -> OAuthToken:
        data = {"client_id": client_id, "scopes": scopes}
        return OAuthToken(
            access_token=self._sign("access", data, ACCESS_TOKEN_SECONDS),
            token_type="Bearer",
            expires_in=ACCESS_TOKEN_SECONDS,
            refresh_token=self._sign("refresh", data, REFRESH_TOKEN_SECONDS),
            scope=" ".join(scopes),
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        if not self._consume(authorization_code.code, authorization_code.expires_at):
            raise TokenError("invalid_grant", "Authorization code already used.")
        return self._issue(authorization_code.client_id, authorization_code.scopes)

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        data = self._verify("refresh", refresh_token)
        if data is None or data["client_id"] != client.client_id:
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=data["client_id"],
            scopes=data["scopes"],
            expires_at=data["exp"],
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        if not self._consume(refresh_token.token, refresh_token.expires_at or 0):
            raise TokenError("invalid_grant", "Refresh token already used.")
        return self._issue(refresh_token.client_id, scopes)

    async def load_access_token(self, token: str) -> AccessToken | None:
        data = self._verify("access", token)
        if data is None:
            return None
        return AccessToken(
            token=token,
            client_id=data["client_id"],
            scopes=data["scopes"],
            expires_at=data["exp"],
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        raise NotImplementedError("Stateless tokens: change the password instead.")


def auth_from_env() -> PasswordOAuthProvider | None:
    """The provider configured by ``MCP_AUTH_*``; ``None`` if all are unset.

    A partial or weak configuration raises: refusing to start beats serving
    resumes without the protection that was asked for.
    """
    values = {name: os.getenv(name, "").strip() for name in ENV_NAMES}
    if not any(values.values()):
        logger.warning("MCP_AUTH_* not set: the HTTP server has NO authentication")
        return None
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise RuntimeError(f"Authentication is incomplete; set {', '.join(missing)}")
    base_url, password, secret = (values[name] for name in ENV_NAMES)
    if len(password) < MIN_PASSWORD_LENGTH:
        raise RuntimeError(
            f"MCP_AUTH_PASSWORD needs at least {MIN_PASSWORD_LENGTH} characters"
        )
    if len(secret) < MIN_SECRET_LENGTH:
        raise RuntimeError(
            f"MCP_AUTH_SECRET needs at least {MIN_SECRET_LENGTH} characters; "
            "generate one with `openssl rand -hex 32`"
        )
    return PasswordOAuthProvider(base_url=base_url, password=password, secret=secret)
