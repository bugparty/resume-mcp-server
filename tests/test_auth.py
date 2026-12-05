"""Password-protected OAuth on the HTTP transport, driven like a real client."""

from __future__ import annotations

import base64
import hashlib
import re
from contextlib import contextmanager
from urllib.parse import parse_qs, urlsplit

import pytest
from sse_starlette.sse import AppStatus
from starlette.testclient import TestClient

from resume_platform.interfaces.mcp import auth, server

BASE_URL = "https://resume.test"
PASSWORD = "correct horse battery"
SECRET = "s" * 40
REDIRECT = "https://client.test/callback"
VERIFIER = "v" * 64
CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest())
    .decode()
    .rstrip("=")
)
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "1"},
    },
}


@pytest.fixture(autouse=True)
def auth_env(monkeypatch):
    monkeypatch.setattr(server, "start_runtime", lambda: None)
    # sse-starlette caches an event bound to the first event loop it sees.
    monkeypatch.setattr(AppStatus, "should_exit_event", None)
    monkeypatch.setattr(server.mcp, "auth", None)
    monkeypatch.setenv("MCP_AUTH_BASE_URL", BASE_URL)
    monkeypatch.setenv("MCP_AUTH_PASSWORD", PASSWORD)
    monkeypatch.setenv("MCP_AUTH_SECRET", SECRET)


@contextmanager
def running_app():
    with TestClient(server.create_http_app(), base_url=BASE_URL) as client:
        yield client


def assert_invalid_grant(response) -> None:
    # FastMCP answers invalid_grant with 401, as the MCP spec asks.
    assert response.status_code == 401, response.text
    assert response.json()["error"] == "invalid_grant"


def register(client, method: str = "none") -> dict:
    response = client.post(
        "/register",
        json={
            "redirect_uris": [REDIRECT],
            "client_name": "<b>Test</b> client",
            "token_endpoint_auth_method": method,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def start_login(client, registered: dict) -> str:
    """Call /authorize; return the signed login request."""
    response = client.get(
        "/authorize",
        params={
            "client_id": registered["client_id"],
            "redirect_uri": REDIRECT,
            "response_type": "code",
            "code_challenge": CHALLENGE,
            "code_challenge_method": "S256",
            "state": "xyz",
        },
        follow_redirects=False,
    )
    assert response.status_code == 302, response.text
    location = urlsplit(response.headers["location"])
    assert location.path == "/login"
    return parse_qs(location.query)["request"][0]


def submit(client, request: str, password: str = PASSWORD):
    return client.post(
        "/login",
        data={"request": request, "password": password},
        follow_redirects=False,
    )


def get_code(client, registered: dict) -> str:
    response = submit(client, start_login(client, registered))
    assert response.status_code == 303, response.text
    location = response.headers["location"]
    assert location.startswith(REDIRECT)
    query = parse_qs(urlsplit(location).query)
    assert query["state"] == ["xyz"]
    return query["code"][0]


def token_request(client, registered: dict, **data):
    data["client_id"] = registered["client_id"]
    if registered.get("client_secret"):
        data["client_secret"] = registered["client_secret"]
    return client.post("/token", data=data)


def exchange(client, registered: dict, code: str, verifier: str = VERIFIER):
    return token_request(
        client,
        registered,
        grant_type="authorization_code",
        code=code,
        redirect_uri=REDIRECT,
        code_verifier=verifier,
    )


def login(client, method: str = "none") -> tuple[dict, dict]:
    registered = register(client, method)
    response = exchange(client, registered, get_code(client, registered))
    assert response.status_code == 200, response.text
    return registered, response.json()


def initialize(client, token: str | None):
    headers = {"Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return client.post("/mcp", json=INITIALIZE, headers=headers)


def test_protected_endpoints_reject_anonymous_requests() -> None:
    with running_app() as client:
        assert initialize(client, None).status_code == 401
        assert initialize(client, "garbage").status_code == 401
        assert client.get("/sse").status_code == 401
        assert client.post("/messages/?session_id=x", json={}).status_code == 401
        assert client.get("/error-logs").status_code == 401
        assert client.get("/health").text == "OK"


def test_discovery_covers_both_transports() -> None:
    with running_app() as client:
        metadata = client.get("/.well-known/oauth-authorization-server").json()
        assert metadata["registration_endpoint"] == f"{BASE_URL}/register"
        for path in ("mcp", "sse"):
            resource = client.get(f"/.well-known/oauth-protected-resource/{path}")
            assert resource.json()["resource"] == f"{BASE_URL}/{path}"


@pytest.mark.parametrize("method", ["none", "client_secret_post"])
def test_password_login_grants_access(method) -> None:
    with running_app() as client:
        _, tokens = login(client, method)
        token = tokens["access_token"]
        assert initialize(client, token).status_code == 200
        bearer = {"Authorization": f"Bearer {token}"}
        assert client.get("/error-logs", headers=bearer).status_code == 200
        assert client.post("/messages/?session_id=x", headers=bearer).status_code != 401


def test_login_page_names_the_destination_and_escapes_the_client() -> None:
    with running_app() as client:
        request = start_login(client, register(client))
        page = client.get("/login", params={"request": request})
        assert page.status_code == 200
        assert "client.test" in page.text
        assert "<b>Test</b>" not in page.text
        assert page.headers["x-frame-options"] == "DENY"
        assert re.search(r'name="password"', page.text)


def test_wrong_password_and_tampered_request_are_refused() -> None:
    with running_app() as client:
        request = start_login(client, register(client))
        wrong = submit(client, request, "nope")
        assert wrong.status_code == 401
        assert "location" not in wrong.headers
        assert submit(client, request + "x").status_code == 400


def test_repeated_failures_lock_the_login() -> None:
    with running_app() as client:
        request = start_login(client, register(client))
        for _ in range(auth.MAX_FAILURES):
            assert submit(client, request, "nope").status_code == 401
        assert submit(client, request).status_code == 429


def test_wrong_verifier_and_reused_code_are_refused() -> None:
    with running_app() as client:
        registered = register(client)
        code = get_code(client, registered)
        assert_invalid_grant(exchange(client, registered, code, "w" * 64))
        assert exchange(client, registered, code).status_code == 200
        assert_invalid_grant(exchange(client, registered, code))


def test_wrong_client_secret_is_refused() -> None:
    with running_app() as client:
        registered = register(client, "client_secret_post")
        code = get_code(client, registered)
        forged = {**registered, "client_secret": "0" * 64}
        assert exchange(client, forged, code).status_code == 401


def test_refresh_rotates_and_tokens_are_not_interchangeable() -> None:
    with running_app() as client:
        registered, tokens = login(client)
        assert initialize(client, tokens["refresh_token"]).status_code == 401
        refresh = {
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
        }
        renewed = token_request(client, registered, **refresh)
        assert renewed.status_code == 200, renewed.text
        assert initialize(client, renewed.json()["access_token"]).status_code == 200
        assert_invalid_grant(token_request(client, registered, **refresh))


def test_tokens_survive_restart_until_password_changes(monkeypatch) -> None:
    with running_app() as client:
        registered, tokens = login(client)
    with running_app() as client:
        assert initialize(client, tokens["access_token"]).status_code == 200
        renewed = token_request(
            client,
            registered,
            grant_type="refresh_token",
            refresh_token=tokens["refresh_token"],
        )
        assert renewed.status_code == 200, renewed.text
    monkeypatch.setenv("MCP_AUTH_PASSWORD", "another password")
    with running_app() as client:
        assert initialize(client, tokens["access_token"]).status_code == 401


def test_expired_access_token_is_refused(monkeypatch) -> None:
    with running_app() as client:
        _, tokens = login(client)
        later = auth.time.time() + auth.ACCESS_TOKEN_SECONDS + 1
        monkeypatch.setattr(auth.time, "time", lambda: later)
        assert initialize(client, tokens["access_token"]).status_code == 401


def test_no_configuration_leaves_server_open(monkeypatch) -> None:
    for name in ("MCP_AUTH_BASE_URL", "MCP_AUTH_PASSWORD", "MCP_AUTH_SECRET"):
        monkeypatch.delenv(name)
    with running_app() as client:
        assert initialize(client, None).status_code == 200
        assert client.get("/error-logs").status_code == 200


@pytest.mark.parametrize(
    "name,value",
    [
        ("MCP_AUTH_PASSWORD", ""),
        ("MCP_AUTH_SECRET", ""),
        ("MCP_AUTH_BASE_URL", ""),
        ("MCP_AUTH_PASSWORD", "short"),
        ("MCP_AUTH_SECRET", "short"),
    ],
)
def test_incomplete_or_weak_configuration_refuses_to_start(
    monkeypatch, name, value
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError, match=name):
        server.create_http_app()
