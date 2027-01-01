"""Google write-OAuth: an owner-only credentials file and a refresh-token access-token provider.

The credentials file (`scribe.google-credentials/v1`) is separate from anything the Collector uses and must list
only Gmail write scopes. Refresh failures report status and Google's short error code, never response bodies.
"""

from __future__ import annotations

import json
import time
import urllib.parse
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scribe.constants import (
    GMAIL_SCOPE_FULL,
    GOOGLE_CREDENTIALS_SCHEMA,
    GOOGLE_TOKEN_EXPIRY_SKEW_SECONDS,
    GOOGLE_TOKEN_URI,
    GOOGLE_WRITE_SCOPES,
)
from scribe.errors import ConfigError
from scribe.google_http import GoogleApiError, HttpRequest, Transport
from scribe.private_fs import read_private_text

__all__ = ["GOOGLE_TOKEN_URI", "AccessTokenProvider", "GoogleCredentials", "load_google_credentials", "scopes_satisfy"]

_KEYS = {"schema", "client_id", "client_secret", "refresh_token", "scopes", "token_uri"}


@dataclass(frozen=True)
class GoogleCredentials:
    client_id: str
    client_secret: str = field(repr=False)
    refresh_token: str = field(repr=False)
    scopes: frozenset[str]


def scopes_satisfy(granted: Iterable[str], required_any_of: Iterable[str]) -> bool:
    """True when `granted` holds full Gmail access or at least one of the acceptable scopes."""
    held = set(granted)
    return GMAIL_SCOPE_FULL in held or bool(held.intersection(required_any_of))


def load_google_credentials(path: Path | str) -> GoogleCredentials:
    text = read_private_text(path, error_cls=ConfigError)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path} is not valid JSON: {exc.msg}") from exc
    if not isinstance(payload, dict) or payload.get("schema") != GOOGLE_CREDENTIALS_SCHEMA:
        raise ConfigError(f"Google credentials must be a JSON object with schema {GOOGLE_CREDENTIALS_SCHEMA}")
    unknown = sorted(set(payload) - _KEYS)
    if unknown:
        raise ConfigError(f"Google credentials have unknown keys: {unknown}")
    if payload.get("token_uri", GOOGLE_TOKEN_URI) != GOOGLE_TOKEN_URI:
        raise ConfigError("Google credentials token_uri must be the Google token endpoint")
    values: dict[str, Any] = {}
    for key in ("client_id", "client_secret", "refresh_token"):
        value = payload.get(key)
        if not isinstance(value, str) or not value.strip() or value != value.strip():
            raise ConfigError(f"Google credentials {key} must be a non-empty string")
        values[key] = value
    scopes = payload.get("scopes")
    if not isinstance(scopes, list) or not scopes or not all(isinstance(s, str) for s in scopes):
        raise ConfigError("Google credentials scopes must be a non-empty list of strings")
    foreign = sorted(set(scopes) - GOOGLE_WRITE_SCOPES)
    if foreign:
        raise ConfigError(f"Google credentials must hold Gmail write scopes only; not allowed: {foreign}")
    return GoogleCredentials(scopes=frozenset(scopes), **values)


class AccessTokenProvider:
    """Exchanges the refresh token for short-lived access tokens and caches them until near expiry."""

    def __init__(
        self,
        credentials: GoogleCredentials,
        transport: Transport,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._credentials = credentials
        self._transport = transport
        self._clock = clock
        self._token: str | None = None
        self._expires_at = 0.0
        self._granted: frozenset[str] = credentials.scopes

    @property
    def granted_scopes(self) -> frozenset[str]:
        """Scopes Google reported on the latest refresh (the file's scopes before the first refresh)."""
        return self._granted

    def invalidate(self) -> None:
        self._token = None

    def token(self, required_any_of: Iterable[str]) -> str:
        """Return a valid access token; `required_any_of` lists the scopes that would permit the call."""
        needed = tuple(required_any_of)
        if not scopes_satisfy(self._credentials.scopes, needed):
            raise ConfigError(f"Credentials lack a required Gmail scope (any of: {sorted(needed)})")
        if self._token is None or self._clock() >= self._expires_at:
            self._refresh()
        if not scopes_satisfy(self._granted, needed):
            raise ConfigError(f"Google did not grant a required Gmail scope (any of: {sorted(needed)})")
        assert self._token is not None
        return self._token

    def _refresh(self) -> None:
        form = urllib.parse.urlencode(
            {
                "grant_type": "refresh_token",
                "refresh_token": self._credentials.refresh_token,
                "client_id": self._credentials.client_id,
                "client_secret": self._credentials.client_secret,
            }
        )
        request = HttpRequest(
            "POST",
            GOOGLE_TOKEN_URI,
            {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            form.encode("ascii"),
        )
        response = self._transport(request)
        payload: Any = None
        try:
            payload = json.loads(response.body.decode("utf-8")) if response.body else None
        except UnicodeDecodeError, json.JSONDecodeError:
            payload = None
        if response.status != 200 or not isinstance(payload, dict):
            reason = payload.get("error") if isinstance(payload, dict) else None
            raise GoogleApiError(response.status, reason if isinstance(reason, str) and len(reason) < 64 else "token")
        token, expires_in = payload.get("access_token"), payload.get("expires_in")
        if not isinstance(token, str) or not token or not isinstance(expires_in, int | float):
            raise GoogleApiError(response.status, "malformed-token-response")
        scope = payload.get("scope")
        self._granted = frozenset(scope.split()) if isinstance(scope, str) and scope else self._credentials.scopes
        self._token = token
        self._expires_at = self._clock() + max(float(expires_in) - GOOGLE_TOKEN_EXPIRY_SKEW_SECONDS, 0.0)
