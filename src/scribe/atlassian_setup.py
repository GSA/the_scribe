"""Build Jira and Confluence write-credential payloads from operator input or an env file.

Values are validated with the same parsers the writers use, so a file written here always loads. The env file is
only read: the source is never modified, and the Scribe gets its own copy in its own `0600` file.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from scribe.confluence.credentials import parse_credentials as parse_confluence_credentials
from scribe.constants import (
    AUTH_ENV_DEFAULT_PREFIX,
    AUTH_ENV_FILE_MAX_BYTES,
    AUTH_ENV_SUFFIXES,
    CONFLUENCE_CONNECTOR,
    CONFLUENCE_CREDENTIALS_SCHEMA,
    JIRA_CONNECTOR,
    JIRA_CREDENTIALS_SCHEMA,
)
from scribe.errors import ConfigError
from scribe.jira_credentials import parse_jira_credentials

_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def _unquote(value: str) -> str:
    """Strip one pair of matching quotes (keeping `#` inside) and any trailing comment; else cut ` #` comments."""
    if value[:1] in ("'", '"'):
        end = value.find(value[0], 1)
        if end > 0:
            return value[1:end]
    return re.sub(r"\s+#.*$", "", value)


def read_env_file(path: Path | str) -> dict[str, str]:
    """Parse `KEY=VALUE` lines (optional `export`, quotes, `#` comments). No expansion; the file is not modified."""
    target = Path(path).expanduser()
    try:
        if not target.is_file():
            raise ConfigError(f"Env file is not a regular file: {target}")
        if target.stat().st_size > AUTH_ENV_FILE_MAX_BYTES:
            raise ConfigError(f"Env file is too large: {target}")
        text = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Cannot read env file {target}: {type(exc).__name__}") from exc
    values: dict[str, str] = {}
    for line in text.splitlines():
        match = _LINE.match(line)
        if match and not line.lstrip().startswith("#"):
            values[match.group(1)] = _unquote(match.group(2))
    return values


def env_file_values(connector: str, env: Mapping[str, str], prefix: str | None = None) -> dict[str, str]:
    """Pick `base_url`, `email` and `token` from parsed env values using `<PREFIX>_BASE_URL` style names."""
    name = (prefix or AUTH_ENV_DEFAULT_PREFIX[connector]).rstrip("_")
    found = {
        field: env[f"{name}_{suffix}"] for field, suffix in AUTH_ENV_SUFFIXES.items() if env.get(f"{name}_{suffix}")
    }
    if not found:
        wanted = ", ".join(f"{name}_{suffix}" for suffix in AUTH_ENV_SUFFIXES.values())
        raise ConfigError(f"Env file has none of: {wanted}")
    return found


def jira_payload(base_url: str, email: str | None, token: str) -> dict[str, Any]:
    """`email` present: basic auth (Cloud API token); absent: bearer (personal access token)."""
    auth: dict[str, Any] = (
        {"type": "basic", "username": email, "password": token} if email else {"type": "bearer", "token": token}
    )
    payload = {"schema": JIRA_CREDENTIALS_SCHEMA, "base_url": base_url.strip(), "auth": auth}
    parse_jira_credentials(payload)
    return payload


def confluence_payload(base_url: str, email: str | None, token: str) -> dict[str, Any]:
    payload: dict[str, Any] = {"schema": CONFLUENCE_CREDENTIALS_SCHEMA, "base_url": base_url.strip(), "token": token}
    if email:
        payload["username"] = email
    parse_confluence_credentials(payload)
    return payload


BUILDERS = {JIRA_CONNECTOR: jira_payload, CONFLUENCE_CONNECTOR: confluence_payload}
