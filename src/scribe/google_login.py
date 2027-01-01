"""Browser OAuth login for Google write credentials: PKCE (S256) with a loopback redirect.

Only Gmail write scopes are requested, so the resulting `scribe.google-credentials/v1` file cannot be confused with
a read-only token. The browser launcher and HTTP transport are injected; tests use a fake for both.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from scribe.constants import (
    GOOGLE_AUTH_URI,
    GOOGLE_CREDENTIALS_SCHEMA,
    GOOGLE_LOGIN_DEFAULT_SCOPES,
    GOOGLE_LOGIN_TIMEOUT_SECONDS,
    GOOGLE_SCOPE_ALIASES,
    GOOGLE_TOKEN_URI,
    GOOGLE_WRITE_SCOPES,
)
from scribe.errors import ConfigError
from scribe.google_http import GoogleApiError, HttpRequest, Transport

_LOOPBACK_HOST = "127.0.0.1"
_PAGE = b"<html><body><p>Scribe sign-in finished. You can close this tab.</p></body></html>"


def resolve_scopes(names: Iterable[str] | None) -> tuple[str, ...]:
    """Map aliases (`modify`, `compose`, ...) or full URLs to Gmail write scopes; refuse anything else."""
    resolved: list[str] = []
    for name in names or GOOGLE_LOGIN_DEFAULT_SCOPES:
        scope = GOOGLE_SCOPE_ALIASES.get(name, name)
        if scope not in GOOGLE_WRITE_SCOPES:
            raise ConfigError(f"Not a Gmail write scope: {name!r} (choose from {sorted(GOOGLE_SCOPE_ALIASES)})")
        if scope not in resolved:
            resolved.append(scope)
    return tuple(resolved)


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode()
    return verifier, challenge


class _CallbackServer(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True
    result: dict[str, str] | None = None
    expected_state = ""


class _Callback(BaseHTTPRequestHandler):
    server: _CallbackServer
    timeout = 5  # seconds a connection may sit idle, so one stalled socket cannot block the real callback

    def do_GET(self) -> None:  # noqa: N802
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        flat = {key: values[0] for key, values in query.items() if values}
        matched = ("code" in flat or "error" in flat) and secrets.compare_digest(
            flat.get("state", ""), self.server.expected_state
        )
        self.send_response(200 if matched else 400)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(_PAGE) if matched else 0))
        self.end_headers()
        if matched:
            self.wfile.write(_PAGE)
            self.server.result = flat

    def log_message(self, *_args: Any) -> None:
        pass


def _decode(body: bytes) -> Any:
    try:
        return json.loads(body.decode("utf-8")) if body else None
    except UnicodeDecodeError, json.JSONDecodeError:
        return None


def google_login(
    client_id: str,
    client_secret: str,
    scopes: Iterable[str],
    transport: Transport,
    open_browser: Callable[[str], object],
    *,
    port: int = 0,
    timeout: float = GOOGLE_LOGIN_TIMEOUT_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Run the consent flow and return a `scribe.google-credentials/v1` payload (not yet written anywhere)."""
    wanted = resolve_scopes(scopes)
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(24)
    try:
        server = _CallbackServer((_LOOPBACK_HOST, port), _Callback)
    except OSError as exc:
        raise ConfigError(f"Cannot listen on {_LOOPBACK_HOST}:{port}: {exc.strerror or type(exc).__name__}") from exc
    server.expected_state = state
    redirect_uri = f"http://{_LOOPBACK_HOST}:{server.server_address[1]}/"
    url = (
        GOOGLE_AUTH_URI
        + "?"
        + urllib.parse.urlencode(
            {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": " ".join(wanted),
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "access_type": "offline",
                "prompt": "consent",
            }
        )
    )
    worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    worker.start()
    try:
        open_browser(url)
        deadline = clock() + timeout
        while server.result is None:
            if deadline - clock() <= 0:
                raise ConfigError("Timed out waiting for the browser sign-in")
            time.sleep(0.02)
    finally:
        server.shutdown()
        server.server_close()
        worker.join(5)
    result = server.result or {}
    if "error" in result:
        code = result["error"]
        raise ConfigError(f"Google sign-in was not completed ({code if len(code) < 64 else 'error'})")
    return _exchange(result["code"], client_id, client_secret, verifier, redirect_uri, wanted, transport)


def _exchange(
    code: str,
    client_id: str,
    client_secret: str,
    verifier: str,
    redirect_uri: str,
    wanted: tuple[str, ...],
    transport: Transport,
) -> dict[str, Any]:
    form = urllib.parse.urlencode(
        {
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        }
    )
    response = transport(
        HttpRequest(
            "POST",
            GOOGLE_TOKEN_URI,
            {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            form.encode("ascii"),
        )
    )
    payload = _decode(response.body)
    if response.status != 200 or not isinstance(payload, dict):
        reason = payload.get("error") if isinstance(payload, dict) else None
        raise GoogleApiError(response.status, reason if isinstance(reason, str) and len(reason) < 64 else "token")
    refresh = payload.get("refresh_token")
    if not isinstance(refresh, str) or not refresh:
        raise ConfigError("Google returned no refresh token; revoke the app's access in your Google account and retry")
    scope = payload.get("scope")
    granted = set(scope.split()) if isinstance(scope, str) and scope else set(wanted)
    kept = [s for s in wanted if s in granted]
    if not kept:
        raise ConfigError("Google did not grant any of the requested Gmail scopes")
    return {
        "schema": GOOGLE_CREDENTIALS_SCHEMA,
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh,
        "scopes": kept,
    }
