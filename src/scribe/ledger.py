"""Append-only local audit ledger (`scribe.action/v1`, JSONL, 0600).

Records carry identifiers, digests, sizes and undo handles only: never bodies, tokens or other content.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import re
import subprocess
import uuid
from pathlib import Path
from typing import Any

from scribe.constants import (
    ACTION_SCHEMA,
    CONNECTORS,
    LEDGER_STATUSES,
    METADATA_DERIVED_SUFFIXES,
    METADATA_FORBIDDEN_WORDS,
    METADATA_MAX_DEPTH,
    METADATA_MAX_ITEMS,
    METADATA_MAX_STRING,
)
from scribe.errors import LedgerError
from scribe.private_fs import check_private_regular, ensure_private_dir

_WORD_RE = re.compile(r"[a-z0-9]+")
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_ID_FIELD_MAX = 512


def validate_metadata(value: Any, where: str = "metadata", *, _depth: int = 0) -> None:
    """Reject content- or secret-shaped keys, oversized strings, deep nesting and non-JSON values."""
    if _depth >= METADATA_MAX_DEPTH + 1:
        raise LedgerError(f"{where} is nested too deeply")
    if value is None or isinstance(value, bool | int | float):
        return
    if isinstance(value, str):
        if len(value) > METADATA_MAX_STRING:
            raise LedgerError(f"{where} holds a string over {METADATA_MAX_STRING} characters; store a digest instead")
        return
    if isinstance(value, list | tuple):
        if len(value) > METADATA_MAX_ITEMS:
            raise LedgerError(f"{where} holds more than {METADATA_MAX_ITEMS} items")
        for index, item in enumerate(value):
            validate_metadata(item, f"{where}[{index}]", _depth=_depth + 1)
        return
    if isinstance(value, dict):
        if len(value) > METADATA_MAX_ITEMS:
            raise LedgerError(f"{where} holds more than {METADATA_MAX_ITEMS} keys")
        for key, item in value.items():
            if not isinstance(key, str):
                raise LedgerError(f"{where} has a non-string key")
            words = _WORD_RE.findall(_CAMEL_RE.sub("_", key).lower())
            candidates = {*words, *(a + b for a, b in zip(words, words[1:], strict=False))}  # `api_key` -> `apikey`
            if METADATA_FORBIDDEN_WORDS & candidates and not (words and words[-1] in METADATA_DERIVED_SUFFIXES):
                raise LedgerError(f"{where} key {key!r} looks like content or a secret; record a digest or size")
            validate_metadata(item, f"{where}.{key}", _depth=_depth + 1)
        return
    raise LedgerError(f"{where} holds a non-JSON value of type {type(value).__name__}")


def validate_identifiers(**fields: Any) -> None:
    """Require each ledger identifier to be a bounded non-empty string (shared with the gate's up-front checks)."""
    for name, text in fields.items():
        if not isinstance(text, str) or not text or len(text) > _ID_FIELD_MAX:
            raise LedgerError(f"Ledger field {name} must be a non-empty string up to {_ID_FIELD_MAX} characters")


def _tracked_location(target: Path) -> bool:
    """True when `target` sits in a Git working tree and is not gitignored there (or Git cannot say)."""
    root = next((parent for parent in (target.parent, *target.parent.parents) if (parent / ".git").exists()), None)
    if root is None:
        return False
    try:
        ignored = subprocess.run(
            ["git", "-C", os.fspath(root), "check-ignore", "-q", "--", os.fspath(target)],
            capture_output=True,
            check=False,
            timeout=10,
        )
    except OSError, subprocess.SubprocessError:
        return True
    return ignored.returncode != 0


class Ledger:
    """Append-only JSONL writer/reader bound to one path."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(os.path.abspath(os.fspath(Path(path).expanduser())))

    def _prepare(self) -> None:
        if _tracked_location(self.path):
            raise LedgerError(f"Refusing a ledger inside a Git working tree that does not gitignore it: {self.path}")
        for parent in (self.path.parent, *self.path.parent.parents):
            if parent.is_symlink():
                raise LedgerError(f"Refusing a ledger path through a symlink: {parent}")
        ensure_private_dir(self.path.parent, error_cls=LedgerError)

    def _open_append(self) -> int:
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(self.path, flags, 0o600)
        except OSError as exc:
            raise LedgerError(f"Cannot open ledger {self.path}: {exc.strerror or exc}") from exc
        try:
            check_private_regular(os.fstat(fd), self.path, error_cls=LedgerError)
        except LedgerError:
            os.close(fd)
            raise
        return fd

    def preflight(self) -> None:
        """Prove the ledger is writable and well formed before any mutation is attempted."""
        self._prepare()
        os.close(self._open_append())
        self._check_tail()

    def _check_tail(self) -> None:
        try:
            with open(self.path, "rb") as handle:
                size = handle.seek(0, os.SEEK_END)
                if size:
                    handle.seek(-1, os.SEEK_END)
                    if handle.read(1) != b"\n":
                        raise LedgerError(f"Ledger {self.path} ends in a torn record; repair it before writing")
        except OSError as exc:
            raise LedgerError(f"Cannot read ledger {self.path}: {exc.strerror or exc}") from exc

    def append(
        self,
        *,
        actor: str,
        connector: str,
        operation: str,
        target_id: str,
        status: str,
        profile: str | None = None,
        batch_id: str | None = None,
        before: dict[str, Any] | None = None,
        after: dict[str, Any] | None = None,
        undo: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if connector not in CONNECTORS:
            raise LedgerError(f"Unknown connector: {connector!r}")
        if status not in LEDGER_STATUSES:
            raise LedgerError(f"Invalid ledger status: {status!r}")
        validate_identifiers(actor=actor, operation=operation, target_id=target_id)
        for name, meta in (("before", before), ("after", after), ("undo", undo), ("error", error)):
            validate_metadata(meta, name)
        record = {
            "schema": ACTION_SCHEMA,
            "action_id": uuid.uuid4().hex,
            "batch_id": batch_id,
            "timestamp": dt.datetime.now(dt.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "actor": actor,
            "profile": profile,
            "connector": connector,
            "operation": operation,
            "target_id": target_id,
            "status": status,
            "before": before,
            "after": after,
            "undo": undo,
            "error": error,
        }
        line = (json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
        self._prepare()
        fd = self._open_append()
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self._check_tail()
            written = os.write(fd, line)
            if written != len(line):
                raise LedgerError(f"Short write to ledger {self.path}")
            os.fsync(fd)
        except OSError as exc:
            raise LedgerError(f"Cannot write ledger {self.path}: {exc.strerror or exc}") from exc
        finally:
            os.close(fd)
        return record

    def read(self) -> list[dict[str, Any]]:
        try:
            before = self.path.stat(follow_symlinks=False)
        except FileNotFoundError:
            return []
        except OSError as exc:
            raise LedgerError(f"Cannot stat ledger {self.path}: {exc}") from exc
        check_private_regular(before, self.path, error_cls=LedgerError)
        try:
            text = self.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise LedgerError(f"Cannot read ledger {self.path}: {exc}") from exc
        records: list[dict[str, Any]] = []
        for number, line in enumerate(text.splitlines(), start=1):
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise LedgerError(f"Ledger {self.path} line {number} is not valid JSON") from exc
            if not isinstance(record, dict) or record.get("schema") != ACTION_SCHEMA:
                raise LedgerError(f"Ledger {self.path} line {number} is not a {ACTION_SCHEMA} record")
            records.append(record)
        return records
