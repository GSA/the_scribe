"""Resolve configuration and state locations (kept apart from the Collector's read-only configuration)."""

from __future__ import annotations

import getpass
import os
from collections.abc import Mapping
from pathlib import Path

from scribe.constants import (
    APP_NAME,
    CONFLUENCE_CREDENTIALS_FILENAME,
    ENV_ACTOR,
    ENV_CONFIG_DIR,
    ENV_CONFLUENCE_CREDENTIALS,
    ENV_GMAIL_RULES,
    ENV_GOOGLE_CREDENTIALS,
    ENV_JIRA_CREDENTIALS,
    ENV_PROFILES_CONFIG,
    ENV_STATE_DIR,
    GMAIL_RULES_FILENAME,
    GOOGLE_CREDENTIALS_FILENAME,
    JIRA_CREDENTIALS_FILENAME,
    LEDGER_FILENAME,
    PROFILES_FILENAME,
)


def _env(environ: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if environ is None else environ


def config_dir(environ: Mapping[str, str] | None = None) -> Path:
    env = _env(environ)
    explicit = env.get(ENV_CONFIG_DIR, "").strip()
    if explicit:
        return Path(explicit).expanduser()
    xdg = env.get("XDG_CONFIG_HOME", "").strip()
    return (Path(xdg).expanduser() if xdg else Path.home() / ".config") / APP_NAME


def state_dir(environ: Mapping[str, str] | None = None) -> Path:
    env = _env(environ)
    explicit = env.get(ENV_STATE_DIR, "").strip()
    if explicit:
        return Path(explicit).expanduser()
    xdg = env.get("XDG_STATE_HOME", "").strip()
    return (Path(xdg).expanduser() if xdg else Path.home() / ".local" / "state") / APP_NAME


def profiles_path(explicit: Path | str | None = None, environ: Mapping[str, str] | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    env = _env(environ)
    from_env = env.get(ENV_PROFILES_CONFIG, "").strip()
    if from_env:
        return Path(from_env).expanduser()
    return config_dir(env) / PROFILES_FILENAME


def confluence_credentials_path(explicit: Path | str | None = None, environ: Mapping[str, str] | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    env = _env(environ)
    from_env = env.get(ENV_CONFLUENCE_CREDENTIALS, "").strip()
    if from_env:
        return Path(from_env).expanduser()
    return config_dir(env) / CONFLUENCE_CREDENTIALS_FILENAME


def jira_credentials_path(explicit: Path | str | None = None, environ: Mapping[str, str] | None = None) -> Path:
    """Jira write credentials: their own file, never the Collector's read-only configuration."""
    if explicit:
        return Path(explicit).expanduser()
    env = _env(environ)
    from_env = env.get(ENV_JIRA_CREDENTIALS, "").strip()
    if from_env:
        return Path(from_env).expanduser()
    return config_dir(env) / JIRA_CREDENTIALS_FILENAME


def google_credentials_path(explicit: Path | str | None = None, environ: Mapping[str, str] | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    env = _env(environ)
    from_env = env.get(ENV_GOOGLE_CREDENTIALS, "").strip()
    if from_env:
        return Path(from_env).expanduser()
    return config_dir(env) / GOOGLE_CREDENTIALS_FILENAME


def ledger_path(environ: Mapping[str, str] | None = None) -> Path:
    return state_dir(environ) / LEDGER_FILENAME


def actor_name(environ: Mapping[str, str] | None = None) -> str:
    explicit = _env(environ).get(ENV_ACTOR, "").strip()
    if explicit:
        return explicit
    try:
        return getpass.getuser()
    except KeyError, OSError:
        return "unknown"


def gmail_rules_path(explicit: Path | str | None = None, environ: Mapping[str, str] | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    env = _env(environ)
    from_env = env.get(ENV_GMAIL_RULES, "").strip()
    if from_env:
        return Path(from_env).expanduser()
    return config_dir(env) / GMAIL_RULES_FILENAME
