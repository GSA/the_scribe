"""`scribe auth status`: check each credential file with one read-only call. Never returns secrets."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from scribe.config import confluence_credentials_path, google_credentials_path, jira_credentials_path
from scribe.confluence.client import ConfluenceClient, HttpTransport
from scribe.confluence.credentials import load_credentials as load_confluence_credentials
from scribe.constants import CONFLUENCE_CONNECTOR, GMAIL_PROFILE_URL, JIRA_CONNECTOR
from scribe.errors import ConfigError, ScribeError
from scribe.google_http import GoogleApiError, HttpRequest, Transport, UrllibTransport, check_google_url
from scribe.google_oauth import AccessTokenProvider, load_google_credentials
from scribe.jira_client import JiraClient
from scribe.jira_credentials import load_jira_credentials

GOOGLE = "google"
SERVICES = (GOOGLE, JIRA_CONNECTOR, CONFLUENCE_CONNECTOR)


def _account(payload: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str) and value and len(value) <= 256:
            return value
    return None


def _google(path: Path, transport: Transport) -> dict[str, Any]:
    creds = load_google_credentials(path)
    tokens = AccessTokenProvider(creds, transport)
    token = tokens.token(creds.scopes)
    url = GMAIL_PROFILE_URL
    check_google_url(url)
    response = transport(HttpRequest("GET", url, {"Authorization": f"Bearer {token}", "Accept": "application/json"}))
    if response.status != 200:
        raise GoogleApiError(response.status, "profile")
    try:
        profile = json.loads(response.body.decode("utf-8"))
    except UnicodeDecodeError, json.JSONDecodeError:
        profile = {}
    return {
        "account": _account(profile, "emailAddress") if isinstance(profile, dict) else None,
        "scopes": sorted(tokens.granted_scopes),
    }


def _jira(path: Path) -> dict[str, Any]:
    me = JiraClient(load_jira_credentials(path)).get_myself()
    return {"account": _account(me, "emailAddress", "displayName", "name")}


def _confluence(path: Path) -> dict[str, Any]:
    me = ConfluenceClient(HttpTransport(load_confluence_credentials(path))).current_user()
    return {"account": _account(me, "email", "displayName", "username")}


def check_service(service: str, path: Path, transport: Transport | None = None) -> dict[str, Any]:
    """One service's status: `ok`, `missing`, `invalid` (file problem) or `failed` (the read-only call failed)."""
    result: dict[str, Any] = {"service": service, "path": str(path)}
    if not path.is_symlink() and not path.exists():
        return {**result, "state": "missing"}
    try:
        if service == GOOGLE:
            detail = _google(path, transport or UrllibTransport())
        elif service == JIRA_CONNECTOR:
            detail = _jira(path)
        else:
            detail = _confluence(path)
    except ConfigError as exc:
        return {**result, "state": "invalid", "detail": str(exc)}
    except ScribeError as exc:
        return {**result, "state": "failed", "detail": str(exc)}
    return {**result, "state": "ok", **detail}


def auth_status(
    environ: Mapping[str, str] | None = None,
    services: tuple[str, ...] = SERVICES,
    transport: Transport | None = None,
) -> list[dict[str, Any]]:
    paths = {
        GOOGLE: google_credentials_path(None, environ),
        JIRA_CONNECTOR: jira_credentials_path(None, environ),
        CONFLUENCE_CONNECTOR: confluence_credentials_path(None, environ),
    }
    return [check_service(name, paths[name], transport) for name in services]
