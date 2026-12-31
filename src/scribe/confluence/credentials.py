"""Confluence write credentials (`scribe.confluence-credentials/v1`): their own owner-only file."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from scribe.config import confluence_credentials_path
from scribe.constants import CONFLUENCE_CREDENTIALS_SCHEMA
from scribe.errors import ConfigError
from scribe.private_fs import read_private_text

_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
_KEYS = frozenset({"schema", "base_url", "username", "token"})


@dataclass(frozen=True)
class ConfluenceCredentials:
    """`base_url` is the REST root's parent (for a cloud site it ends in `/wiki`). `username` selects basic auth."""

    base_url: str
    token: str = field(repr=False)
    username: str | None = None


def parse_credentials(payload: Any) -> ConfluenceCredentials:
    if not isinstance(payload, dict):
        raise ConfigError("Confluence credentials must be a JSON object")
    if payload.get("schema") != CONFLUENCE_CREDENTIALS_SCHEMA:
        raise ConfigError(f"Unsupported credentials schema (expected {CONFLUENCE_CREDENTIALS_SCHEMA})")
    extra = sorted(set(payload) - _KEYS)
    if extra:
        raise ConfigError(f"Confluence credentials have unknown keys: {extra}")
    base_url, token, username = payload.get("base_url"), payload.get("token"), payload.get("username")
    if not isinstance(token, str) or not token.strip():
        raise ConfigError("Confluence credentials need a non-empty 'token'")
    if username is not None and (not isinstance(username, str) or not username.strip()):
        raise ConfigError("Confluence credentials 'username' must be a non-empty string when present")
    if not isinstance(base_url, str):
        raise ConfigError("Confluence credentials need a 'base_url'")
    parts = urlsplit(base_url)
    loopback = parts.scheme == "http" and (parts.hostname or "") in _LOOPBACK
    if parts.scheme != "https" and not loopback:
        raise ConfigError("Confluence base_url must be https (plain http only for loopback)")
    if not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise ConfigError("Confluence base_url must be a bare URL without credentials, query or fragment")
    return ConfluenceCredentials(base_url=base_url.rstrip("/"), token=token.strip(), username=username)


def load_credentials(
    explicit: Path | str | None = None, environ: Mapping[str, str] | None = None
) -> ConfluenceCredentials:
    path = confluence_credentials_path(explicit, environ)
    try:
        payload = json.loads(read_private_text(path, error_cls=ConfigError))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path} is not valid JSON: {exc.msg}") from exc
    return parse_credentials(payload)
