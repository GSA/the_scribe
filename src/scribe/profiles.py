"""Profile schema (`scribe.profiles/v1`): explicit per-connector scope allowlists, owner-only on disk.

Every allowlist defaults to empty, which refuses everything: scope is opt-in, never inferred.
An explicit `"*"` entry (Jira projects, Confluence spaces, recipient domains) allows any valid target of that kind.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scribe.constants import ALLOWLIST_WILDCARD, PROFILES_SCHEMA
from scribe.errors import ConfigError
from scribe.private_fs import read_private_text

JIRA_PROJECT_RE = re.compile(r"[A-Z][A-Z0-9_]*")
CONFLUENCE_SPACE_RE = re.compile(r"~?[A-Za-z0-9][A-Za-z0-9_.-]*")
DOMAIN_RE = re.compile(r"(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+")
LABEL_MAX = 225

# section -> key -> validator name
_SECTIONS: dict[str, dict[str, str]] = {
    "jira": {"allow_projects": "jira_project"},
    "confluence": {"allow_spaces": "confluence_space"},
    "email": {"allow_recipient_domains": "domain", "allow_cui_recipient_domains": "cui_domain"},
    "gmail": {"protected_labels": "label"},
}


def _normalize(kind: str, value: Any, where: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ConfigError(f"{where}: entries must be non-empty strings without surrounding whitespace")
    if value == ALLOWLIST_WILDCARD and kind not in ("label", "cui_domain"):
        return value
    if kind == "jira_project":
        if not JIRA_PROJECT_RE.fullmatch(value):
            raise ConfigError(f"{where}: {value!r} is not an exact Jira project key (or '*')")
        return value
    if kind == "confluence_space":
        if not CONFLUENCE_SPACE_RE.fullmatch(value):
            raise ConfigError(f"{where}: {value!r} is not an exact Confluence space key (or '*')")
        return value
    if kind == "cui_domain":  # exact domains only; deliberately separate from "domain" so no wildcard can apply
        lowered = value.lower()
        if not DOMAIN_RE.fullmatch(lowered):
            raise ConfigError(f"{where}: {value!r} is not an exact domain (no wildcards, no addresses)")
        return lowered
    if kind == "domain":
        lowered = value.lower()
        if not DOMAIN_RE.fullmatch(lowered):
            raise ConfigError(f"{where}: {value!r} is not an exact domain (or '*'; no addresses)")
        return lowered
    if len(value) > LABEL_MAX or "*" in value or any(ch in value for ch in "\r\n\t"):
        raise ConfigError(f"{where}: {value!r} is not a usable Gmail label name")
    return value.casefold()


def _allowlist(section: Mapping[str, Any], section_name: str, key: str, kind: str, profile: str) -> frozenset[str]:
    where = f"profile {profile!r} {section_name}.{key}"
    raw = section.get(key, [])
    if not isinstance(raw, list):
        raise ConfigError(f"{where} must be a list")
    return frozenset(_normalize(kind, item, where) for item in raw)


@dataclass(frozen=True)
class Profile:
    name: str
    jira_allow_projects: frozenset[str] = frozenset()
    confluence_allow_spaces: frozenset[str] = frozenset()
    email_allow_recipient_domains: frozenset[str] = frozenset()
    email_allow_cui_recipient_domains: frozenset[str] = frozenset()
    gmail_protected_labels: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ProfilesManifest:
    profiles: Mapping[str, Profile]
    default_profile: str | None = None
    path: Path | None = field(default=None, compare=False)

    def select(self, name: str | None) -> Profile:
        chosen = name or self.default_profile
        if chosen is None:
            if len(self.profiles) == 1:
                return next(iter(self.profiles.values()))
            raise ConfigError(f"Select a profile with --profile; available: {sorted(self.profiles)}")
        try:
            return self.profiles[chosen]
        except KeyError:
            raise ConfigError(f"Unknown profile {chosen!r}; available: {sorted(self.profiles)}") from None


def _parse_profile(name: str, spec: Any) -> Profile:
    if not isinstance(spec, dict):
        raise ConfigError(f"profile {name!r} must be an object")
    unknown = sorted(set(spec) - set(_SECTIONS))
    if unknown:
        raise ConfigError(f"profile {name!r} has unknown sections: {unknown}")
    values: dict[str, frozenset[str]] = {}
    for section_name, keys in _SECTIONS.items():
        section = spec.get(section_name, {})
        if not isinstance(section, dict):
            raise ConfigError(f"profile {name!r} section {section_name!r} must be an object")
        extra = sorted(set(section) - set(keys))
        if extra:
            raise ConfigError(f"profile {name!r} section {section_name!r} has unknown keys: {extra}")
        for key, kind in keys.items():
            values[f"{section_name}_{key}"] = _allowlist(section, section_name, key, kind, name)
    return Profile(name=name, **values)


def parse_profiles(payload: Any, *, path: Path | None = None) -> ProfilesManifest:
    if not isinstance(payload, dict):
        raise ConfigError("Profiles configuration must be a JSON object")
    if payload.get("schema") != PROFILES_SCHEMA:
        raise ConfigError(f"Unsupported profiles schema: {payload.get('schema')!r} (expected {PROFILES_SCHEMA})")
    raw = payload.get("profiles")
    if not isinstance(raw, dict) or not raw:
        raise ConfigError("Profiles configuration must define a non-empty 'profiles' object")
    profiles = {str(name): _parse_profile(str(name), spec) for name, spec in raw.items()}
    default = payload.get("default_profile")
    if default is not None and (not isinstance(default, str) or default not in profiles):
        raise ConfigError(f"default_profile {default!r} is not defined in profiles: {sorted(profiles)}")
    return ProfilesManifest(profiles=profiles, default_profile=default, path=path)


def load_profiles(path: Path | str) -> ProfilesManifest:
    target = Path(path).expanduser()
    text = read_private_text(target, error_cls=ConfigError)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{target} is not valid JSON: {exc.msg}") from exc
    return parse_profiles(payload, path=target)
