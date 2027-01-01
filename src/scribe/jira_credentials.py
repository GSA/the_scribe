"""Jira write credentials (`scribe.jira-credentials/v1`): their own owner-only file, never the Collector's.

```json
{
  "schema": "scribe.jira-credentials/v1",
  "base_url": "https://jira-gateway.example.org",
  "api_prefix": "/rest/api/2",
  "auth": {"type": "bearer", "token": "..."},
  "headers": {"x-api-key": "..."}
}
```

`auth` is `bearer` (`token`) or `basic` (`username`, `password`). `headers` carries gateway headers such as an API
key. `api_prefix` is optional. The base URL may include a gateway path prefix. `deployment` is optional: `server`
(Jira Server or Data Center, the default) or `cloud`; it selects the issue search endpoint.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from scribe.constants import JIRA_CREDENTIALS_SCHEMA, JIRA_DEFAULT_API_PREFIX, JIRA_DEPLOYMENT_SERVER, JIRA_DEPLOYMENTS
from scribe.errors import ConfigError
from scribe.private_fs import read_private_text

_PREFIX_RE = re.compile(r"/[A-Za-z0-9_.\-/]*")
_HEADER_NAME_RE = re.compile(r"[A-Za-z0-9-]{1,64}")
_RESERVED_HEADERS = frozenset(
    {"authorization", "content-type", "content-length", "host", "x-atlassian-token", "cookie", "accept"}
)
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


@dataclass(frozen=True)
class JiraCredentials:
    base_url: str
    api_prefix: str = JIRA_DEFAULT_API_PREFIX
    auth_header: str = field(default="", repr=False)
    headers: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    deployment: str = JIRA_DEPLOYMENT_SERVER


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value or any(ch in value for ch in "\r\n\x00"):
        raise ConfigError(f"Jira credentials: {where} must be a non-empty single-line string")
    return value


def _base_url(value: Any) -> str:
    text = _text(value, "base_url")
    parts = urlsplit(text)
    host = parts.hostname or ""
    if parts.scheme != "https" and not (parts.scheme == "http" and host in _LOOPBACK_HOSTS):
        raise ConfigError("Jira credentials: base_url must be https (http only for loopback testing)")
    if not host or parts.username or parts.password or parts.query or parts.fragment:
        raise ConfigError("Jira credentials: base_url must be a plain URL without userinfo, query or fragment")
    return text.rstrip("/")


def _prefix(value: Any) -> str:
    text = _text(value, "api_prefix")
    if not _PREFIX_RE.fullmatch(text) or ".." in text:
        raise ConfigError("Jira credentials: api_prefix must be a plain absolute path such as /rest/api/2")
    return text.rstrip("/")


def _auth_header(auth: Any) -> str:
    if not isinstance(auth, dict):
        raise ConfigError("Jira credentials: auth must be an object")
    kind = auth.get("type")
    if kind == "bearer":
        return "Bearer " + _text(auth.get("token"), "auth.token")
    if kind == "basic":
        user, password = _text(auth.get("username"), "auth.username"), _text(auth.get("password"), "auth.password")
        return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode("ascii")
    raise ConfigError("Jira credentials: auth.type must be 'bearer' or 'basic'")


def _headers(raw: Any) -> tuple[tuple[str, str], ...]:
    if raw is None:
        return ()
    if not isinstance(raw, dict):
        raise ConfigError("Jira credentials: headers must be an object")
    pairs = []
    for name, value in raw.items():
        if not _HEADER_NAME_RE.fullmatch(name) or name.lower() in _RESERVED_HEADERS:
            raise ConfigError(f"Jira credentials: header {name!r} is not allowed")
        pairs.append((name, _text(value, f"headers.{name}")))
    return tuple(pairs)


def _deployment(value: Any) -> str:
    if value not in JIRA_DEPLOYMENTS:
        raise ConfigError(f"Jira credentials: deployment must be one of {list(JIRA_DEPLOYMENTS)}")
    return value


def parse_jira_credentials(payload: Any) -> JiraCredentials:
    if not isinstance(payload, dict) or payload.get("schema") != JIRA_CREDENTIALS_SCHEMA:
        raise ConfigError(f"Jira credentials must be a JSON object with schema {JIRA_CREDENTIALS_SCHEMA}")
    unknown = sorted(set(payload) - {"schema", "base_url", "api_prefix", "auth", "headers", "deployment"})
    if unknown:
        raise ConfigError(f"Jira credentials have unknown keys: {unknown}")
    return JiraCredentials(
        base_url=_base_url(payload.get("base_url")),
        api_prefix=_prefix(payload.get("api_prefix", JIRA_DEFAULT_API_PREFIX)),
        auth_header=_auth_header(payload.get("auth")),
        headers=_headers(payload.get("headers")),
        deployment=_deployment(payload.get("deployment", JIRA_DEPLOYMENT_SERVER)),
    )


def load_jira_credentials(path: Path | str) -> JiraCredentials:
    target = Path(path).expanduser()
    text = read_private_text(target, error_cls=ConfigError)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{target} is not valid JSON: {exc.msg}") from exc
    return parse_jira_credentials(payload)
