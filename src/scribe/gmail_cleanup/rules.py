"""Cleanup rules (`scribe.gmail-rules/v1`): strict parsing, with queries that fail closed when empty or too broad."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from scribe.constants import (
    GMAIL_ACTIONS,
    GMAIL_MAX_BATCH_CEILING,
    GMAIL_MAX_BATCH_DEFAULT,
    GMAIL_MIN_AGE_CEILING_DAYS,
    GMAIL_QUERY_MAX,
    GMAIL_RULES_SCHEMA,
)
from scribe.errors import ConfigError
from scribe.private_fs import read_private_text

LABEL_MAX = 225
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_RULE_KEYS = {"name", "query", "min_age_days", "action", "label", "max_batch"}
_REQUIRED_KEYS = {"name", "query", "min_age_days", "action"}

# A query needs a positive term on one of these operators; bare words, is:/has:/in: terms and negations are not enough.
_ANCHORS = frozenset({"from", "to", "cc", "list", "subject", "category", "label", "filename"})
_BROAD_VALUES = {
    "label": frozenset({"inbox", "unread", "read", "starred", "important", "sent", "draft", "drafts", "trash", "spam"}),
    "category": frozenset({"primary"}),
}
_FORBIDDEN_RE = re.compile(r"(?<![A-Za-z0-9_])OR(?![A-Za-z0-9_])|[|{}]|(?:^|[\s(])-?in:")
_ANCHOR_RE = re.compile(r"([a-z]+):(.+)", re.DOTALL)


@dataclass(frozen=True)
class Rule:
    name: str
    query: str
    min_age_days: int
    action: str
    label: str | None = None
    max_batch: int = GMAIL_MAX_BATCH_DEFAULT


def _tokens(query: str) -> list[str]:
    """Split on top-level whitespace, keeping quoted phrases and parenthesised groups whole."""
    tokens: list[str] = []
    current: list[str] = []
    depth = 0
    quoted = False
    for ch in query:
        if ch == '"':
            quoted = not quoted
        elif not quoted and ch == "(":
            depth += 1
        elif not quoted and ch == ")":
            depth -= 1
            if depth < 0:
                raise ConfigError("unbalanced parentheses")
        if ch.isspace() and not quoted and depth == 0:
            if current:
                tokens.append("".join(current))
                current = []
        else:
            current.append(ch)
    if quoted or depth:
        raise ConfigError("unbalanced quotes or parentheses")
    if current:
        tokens.append("".join(current))
    return tokens


def _is_anchor(token: str) -> bool:
    match = _ANCHOR_RE.fullmatch(token)
    if not match or match.group(1) not in _ANCHORS:
        return False
    operator, value = match.group(1), match.group(2).strip('()" ')
    if len(value) < 3 or "*" in value:
        return False
    return value.casefold() not in _BROAD_VALUES.get(operator, frozenset())


def validate_query(query: Any) -> str:
    """Return a stripped query or raise ConfigError; the engine ANDs it with age and protected-label exclusions."""
    if not isinstance(query, str) or not query.strip():
        raise ConfigError("query must be a non-empty string")
    query = query.strip()
    if len(query) > GMAIL_QUERY_MAX or any(ord(ch) < 32 for ch in query):
        raise ConfigError(f"query must be printable and at most {GMAIL_QUERY_MAX} characters")
    if _FORBIDDEN_RE.search(query):
        raise ConfigError(
            "query may not use OR, groups of alternatives or in: operators (the engine adds its own scope)"
        )
    try:
        tokens = _tokens(query)
    except ConfigError as exc:
        raise ConfigError(f"query has {exc}") from None
    if not any(_is_anchor(token) for token in tokens):
        raise ConfigError(
            "query is too broad: include a specific from:, to:, list:, subject:, category:, label: or filename: term"
        )
    return query


def _parse_rule(spec: Any, index: int) -> Rule:
    where = f"rule #{index + 1}"
    if not isinstance(spec, dict):
        raise ConfigError(f"{where} must be an object")
    name = spec.get("name")
    if isinstance(name, str):
        where = f"rule {name!r}"
    unknown = sorted(set(spec) - _RULE_KEYS)
    missing = sorted(_REQUIRED_KEYS - set(spec))
    if unknown or missing:
        raise ConfigError(f"{where}: unknown keys {unknown}, missing keys {missing}")
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
        raise ConfigError(f"{where}: name must be lowercase letters, digits, '-' or '_' (max 64)")
    try:
        query = validate_query(spec["query"])
    except ConfigError as exc:
        raise ConfigError(f"{where}: {exc}") from None
    age = spec["min_age_days"]
    if isinstance(age, bool) or not isinstance(age, int) or not 1 <= age <= GMAIL_MIN_AGE_CEILING_DAYS:
        raise ConfigError(f"{where}: min_age_days must be an integer from 1 to {GMAIL_MIN_AGE_CEILING_DAYS}")
    action = spec["action"]
    if action not in GMAIL_ACTIONS:
        raise ConfigError(f"{where}: action must be one of {list(GMAIL_ACTIONS)} (no permanent delete)")
    batch = spec.get("max_batch", GMAIL_MAX_BATCH_DEFAULT)
    if isinstance(batch, bool) or not isinstance(batch, int) or not 1 <= batch <= GMAIL_MAX_BATCH_CEILING:
        raise ConfigError(f"{where}: max_batch must be an integer from 1 to {GMAIL_MAX_BATCH_CEILING}")
    label = spec.get("label")
    if action == "label":
        if not isinstance(label, str) or not label.strip() or label != label.strip() or len(label) > LABEL_MAX:
            raise ConfigError(f"{where}: the label action needs an exact label name")
        if "*" in label or any(ch in label for ch in "\r\n\t"):
            raise ConfigError(f"{where}: {label!r} is not a usable Gmail label name")
    elif label is not None:
        raise ConfigError(f"{where}: label is only valid with the label action")
    return Rule(name=name, query=query, min_age_days=age, action=action, label=label, max_batch=batch)


def parse_rules(payload: Any) -> list[Rule]:
    if not isinstance(payload, dict) or payload.get("schema") != GMAIL_RULES_SCHEMA:
        raise ConfigError(f"Gmail rules must be a JSON object with schema {GMAIL_RULES_SCHEMA}")
    unknown = sorted(set(payload) - {"schema", "rules"})
    if unknown:
        raise ConfigError(f"Gmail rules have unknown keys: {unknown}")
    raw = payload.get("rules")
    if not isinstance(raw, list) or not raw:
        raise ConfigError("Gmail rules must define a non-empty 'rules' list")
    rules = [_parse_rule(spec, index) for index, spec in enumerate(raw)]
    names = [rule.name for rule in rules]
    if len(set(names)) != len(names):
        raise ConfigError("Gmail rule names must be unique")
    return rules


def load_rules(path: Path | str) -> list[Rule]:
    target = Path(path).expanduser()
    try:
        payload = json.loads(read_private_text(target, error_cls=ConfigError))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{target} is not valid JSON: {exc.msg}") from exc
    return parse_rules(payload)


def rules_digest(rules: Iterable[Rule], protected_labels: Iterable[str]) -> str:
    """Stable digest of the rules and protected labels in force, recorded so a ledger run can be tied to them."""
    canonical = json.dumps(
        {"rules": [asdict(rule) for rule in rules], "protected": sorted(protected_labels)},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
