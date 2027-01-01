"""Jira writer: build `PlannedAction`s for comments, issues, transitions and attachments, and execute them.

Planning is offline and side-effect free: dry-run needs no credentials or network. Only the executor (run by the gate
after the scope check, and only with `--apply`) talks to Jira. Previews and ledger records carry identifiers,
lengths and digests, never comment or description text.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from scribe.constants import (
    JIRA_ATTACHMENT_MAX_BYTES,
    JIRA_COMMENT_PAGE_SIZE,
    JIRA_COMMENT_SCAN_MAX,
    JIRA_CONNECTOR,
    JIRA_FILENAME_MAX_CHARS,
    JIRA_IDEMPOTENCY_COMMENT_MARKER,
    JIRA_IDEMPOTENCY_KEY_MAX,
    JIRA_IDEMPOTENCY_LABEL_PREFIX,
    JIRA_INPUT_FILE_MAX_BYTES,
    JIRA_OP_ATTACH,
    JIRA_OP_COMMENT,
    JIRA_OP_CREATE,
    JIRA_OP_TRANSITION,
    JIRA_OP_UPDATE,
    JIRA_SUMMARY_MAX_CHARS,
    JIRA_TEXT_MAX_CHARS,
)
from scribe.gate import ActionOutcome, PlannedAction
from scribe.jira_client import (
    JiraAttachmentChangedError,
    JiraClient,
    JiraError,
    JiraInputError,
    JiraResponseError,
    JiraTransitionError,
)
from scribe.profiles import JIRA_PROJECT_RE

_ISSUE_KEY_RE = re.compile(r"[A-Z][A-Z0-9_]*-[0-9]+")
_IDEMPOTENCY_KEY_RE = re.compile(r"[A-Za-z0-9._:-]+")
_FIELD_NAME_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
# Fields the operator sets through dedicated options (or must never set through the raw field map).
_RESERVED_FIELDS = frozenset({"project", "issuetype", "summary", "description", "labels"})
_TRANSITION_STATUS_FIELDS = ("status",)


@dataclass(frozen=True)
class JiraAction(PlannedAction):
    """A planned Jira mutation plus the private payload the executor needs (never previewed or ledgered)."""

    payload: Mapping[str, Any] = field(default_factory=dict)


class JiraApi(Protocol):
    """The client surface the executor uses; tests substitute a fake."""

    def get_issue(self, key: str, fields: tuple[str, ...]) -> dict[str, Any]: ...
    def search_issue_keys(self, jql: str, limit: int) -> list[str]: ...
    def list_comments(self, key: str, start_at: int, max_results: int) -> dict[str, Any]: ...
    def add_comment(self, key: str, body: str) -> dict[str, Any]: ...
    def create_issue(self, fields: dict[str, Any]) -> dict[str, Any]: ...
    def update_issue(self, key: str, fields: dict[str, Any], update: dict[str, Any]) -> None: ...
    def get_transitions(self, key: str) -> list[dict[str, Any]]: ...
    def transition_issue(self, key: str, transition_id: str, fields: dict[str, Any]) -> None: ...
    def add_attachment(self, key: str, filename: str, data: bytes) -> list[dict[str, Any]]: ...
    def download_attachment(self, attachment_id: str, max_bytes: int) -> bytes: ...


def _sha256(data: bytes | str) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


# ---------------------------------------------------------------- input validation


def _issue_key(value: str) -> str:
    if not isinstance(value, str) or not _ISSUE_KEY_RE.fullmatch(value):
        raise JiraInputError(f"Not a Jira issue key (expected like DEMO-1): {value!r}")
    return value


def _project_key(value: str) -> str:
    if not isinstance(value, str) or not JIRA_PROJECT_RE.fullmatch(value):
        raise JiraInputError(f"Not a Jira project key (expected like DEMO): {value!r}")
    return value


def _text(value: str | None, name: str, *, limit: int = JIRA_TEXT_MAX_CHARS, single_line: bool = False) -> str:
    if not isinstance(value, str) or not value.strip():
        raise JiraInputError(f"{name} must not be empty")
    if len(value) > limit:
        raise JiraInputError(f"{name} is over {limit} characters")
    if "\x00" in value or (single_line and ("\n" in value or "\r" in value)):
        raise JiraInputError(f"{name} contains characters Jira will not accept")
    return value


def _idempotency_key(value: str | None) -> str | None:
    if value is None:
        return None
    if not _IDEMPOTENCY_KEY_RE.fullmatch(value) or len(value) > JIRA_IDEMPOTENCY_KEY_MAX:
        raise JiraInputError(f"Idempotency key must match [A-Za-z0-9._:-] and be at most {JIRA_IDEMPOTENCY_KEY_MAX}")
    return value


def read_regular_file(path: Path | str, max_bytes: int) -> bytes:
    """Read a regular, non-symlink local file up to `max_bytes`."""
    target = os.fspath(Path(path).expanduser())
    try:
        fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:
        raise JiraInputError(f"Cannot open {target}: {exc.strerror or 'refused (symlinks are not followed)'}") from None
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise JiraInputError(f"Not a regular file: {target}")
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise JiraInputError(f"{target} is over {max_bytes} bytes")
    return data


def read_text_input(value: str | None, file: str | None, name: str, *, stdin_reader=None) -> str | None:
    """Resolve `--x` / `--x-file` (`-` reads stdin). Returns None when neither is given."""
    if value is not None and file is not None:
        raise JiraInputError(f"Give {name} inline or from a file, not both")
    if file is None:
        return value
    if file == "-":
        if stdin_reader is None:
            raise JiraInputError("stdin is not available")
        data = stdin_reader(JIRA_INPUT_FILE_MAX_BYTES + 1)
        if len(data) > JIRA_INPUT_FILE_MAX_BYTES:
            raise JiraInputError(f"{name} is over {JIRA_INPUT_FILE_MAX_BYTES} bytes")
    else:
        data = read_regular_file(file, JIRA_INPUT_FILE_MAX_BYTES)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise JiraInputError(f"{name} is not valid UTF-8") from None


def load_extra_fields(path: str | None) -> dict[str, Any]:
    """Read a JSON object of additional issue fields (custom fields); reject keys with dedicated options."""
    if path is None:
        return {}
    try:
        data = json.loads(read_regular_file(path, JIRA_INPUT_FILE_MAX_BYTES))
    except ValueError:
        raise JiraInputError("Extra fields file is not valid JSON") from None
    if not isinstance(data, dict):
        raise JiraInputError("Extra fields file must hold a JSON object of field names to values")
    return _checked_extra_fields(data)


def _checked_extra_fields(fields: Mapping[str, Any] | None) -> dict[str, Any]:
    """Reject unusable or reserved names so extra fields cannot override the scope-checked project or issue type."""
    checked = dict(fields or {})
    for name in checked:
        if not isinstance(name, str) or not _FIELD_NAME_RE.fullmatch(name):
            raise JiraInputError(f"Unusable field name in extra fields: {name!r}")
        if name in _RESERVED_FIELDS:
            raise JiraInputError(f"Set {name!r} with its own option, not the extra fields")
    return checked


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _labels(values: Sequence[str] | None, name: str) -> list[str]:
    cleaned = []
    for label in values or ():
        if not isinstance(label, str) or not label or re.search(r"\s", label) or len(label) > 255:
            raise JiraInputError(f"{name} {label!r} must be a non-empty label without spaces")
        cleaned.append(label)
    return cleaned


def idempotency_label(key: str) -> str:
    return f"{JIRA_IDEMPOTENCY_LABEL_PREFIX}{_sha256(key)[:16]}"


# ---------------------------------------------------------------- planning


def plan_comment(
    issue: str, body: str | None, *, idempotency_key: str | None = None, allow_duplicate: bool = False
) -> JiraAction:
    issue = _issue_key(issue)
    text = _text(body, "Comment body")
    key = _idempotency_key(idempotency_key)
    guard = "off" if allow_duplicate else ("key" if key else "body-match")
    final = text + (f"\n\n{JIRA_IDEMPOTENCY_COMMENT_MARKER}{key}" if key else "")
    if len(final) > JIRA_TEXT_MAX_CHARS:
        raise JiraInputError(f"Comment body with its idempotency marker is over {JIRA_TEXT_MAX_CHARS} characters")
    preview: dict[str, Any] = {
        "issue": issue,
        "body_length": len(final),
        "body_sha256": _sha256(final),
        "duplicate_guard": guard,
    }
    if key:
        preview["idempotency_key"] = key
    payload = {"issue": issue, "body": final, "key": key, "guard": guard}
    return JiraAction(JIRA_CONNECTOR, JIRA_OP_COMMENT, issue, preview, payload=payload)


def plan_create(
    project: str,
    issue_type: str,
    summary: str,
    *,
    description: str | None = None,
    labels: Sequence[str] | None = None,
    extra_fields: Mapping[str, Any] | None = None,
    idempotency_key: str | None = None,
) -> JiraAction:
    project = _project_key(project)
    issue_type = _text(issue_type, "Issue type", limit=64, single_line=True)
    summary = _text(summary, "Summary", limit=JIRA_SUMMARY_MAX_CHARS, single_line=True)
    key = _idempotency_key(idempotency_key)
    label_list = _labels(labels, "Label")
    if key:
        label_list.append(idempotency_label(key))
    fields: dict[str, Any] = {
        "project": {"key": project},
        "issuetype": {"name": issue_type},
        "summary": summary,
        **_checked_extra_fields(extra_fields),
    }
    if description is not None:
        fields["description"] = _text(description, "Description")
    if label_list:
        fields["labels"] = list(dict.fromkeys(label_list))
    preview: dict[str, Any] = {
        "project": project,
        "issue_type": issue_type,
        "summary_length": len(summary),
        "summary_sha256": _sha256(summary),
        "fields": sorted(fields),
        "fields_sha256": _sha256(_canonical(fields)),
        "duplicate_guard": "label-search" if key else "off",
    }
    if description is not None:
        preview["description_length"] = len(description)
    if key:
        preview["idempotency_key"] = key
        preview["idempotency_label"] = idempotency_label(key)
    payload = {"project": project, "fields": fields, "key": key}
    return JiraAction(JIRA_CONNECTOR, JIRA_OP_CREATE, project, preview, payload=payload)


def plan_update(
    issue: str,
    *,
    summary: str | None = None,
    description: str | None = None,
    add_labels: Sequence[str] | None = None,
    remove_labels: Sequence[str] | None = None,
    extra_fields: Mapping[str, Any] | None = None,
) -> JiraAction:
    issue = _issue_key(issue)
    fields: dict[str, Any] = _checked_extra_fields(extra_fields)
    if summary is not None:
        fields["summary"] = _text(summary, "Summary", limit=JIRA_SUMMARY_MAX_CHARS, single_line=True)
    if description is not None:
        fields["description"] = _text(description, "Description")
    update: dict[str, Any] = {}
    label_ops = [{"add": label} for label in _labels(add_labels, "Added label")]
    label_ops += [{"remove": label} for label in _labels(remove_labels, "Removed label")]
    if label_ops:
        update["labels"] = label_ops
    if not fields and not update:
        raise JiraInputError("Nothing to update: give a field, summary, description or label option")
    preview: dict[str, Any] = {
        "issue": issue,
        "fields": sorted({*fields, *update}),
        "fields_sha256": _sha256(_canonical({"fields": fields, "update": update})),
    }
    if "summary" in fields:
        preview["summary_length"] = len(fields["summary"])
        preview["summary_sha256"] = _sha256(fields["summary"])
    if description is not None:
        preview["description_length"] = len(description)
    if label_ops:
        preview["labels_added"] = [op["add"] for op in label_ops if "add" in op]
        preview["labels_removed"] = [op["remove"] for op in label_ops if "remove" in op]
    payload = {"issue": issue, "fields": fields, "update": update}
    return JiraAction(JIRA_CONNECTOR, JIRA_OP_UPDATE, issue, preview, payload=payload)


def plan_transition(issue: str, to: str, *, extra_fields: Mapping[str, Any] | None = None) -> JiraAction:
    issue = _issue_key(issue)
    to = _text(to, "Transition", limit=128, single_line=True)
    fields = _checked_extra_fields(extra_fields)
    preview: dict[str, Any] = {"issue": issue, "transition": to}
    if fields:
        preview["fields"] = sorted(fields)
        preview["fields_sha256"] = _sha256(_canonical(fields))
    return JiraAction(
        JIRA_CONNECTOR, JIRA_OP_TRANSITION, issue, preview, payload={"issue": issue, "to": to, "fields": fields}
    )


def safe_filename(name: str) -> str:
    if (
        not isinstance(name, str)
        or not name.strip()
        or len(name) > JIRA_FILENAME_MAX_CHARS
        or any(sep in name for sep in '/\\"')
        or _CONTROL_RE.search(name)
        or name in {".", ".."}
    ):
        raise JiraInputError(
            "Attachment name must be a plain file name (no path separators, quotes or control characters)"
        )
    return name


def plan_attach(issue: str, path: str, *, name: str | None = None) -> JiraAction:
    issue = _issue_key(issue)
    filename = safe_filename(name if name is not None else Path(path).name)
    data = read_regular_file(path, JIRA_ATTACHMENT_MAX_BYTES)
    if not data:
        raise JiraInputError("Refusing to attach an empty file")
    digest = _sha256(data)
    preview = {"issue": issue, "filename": filename, "size_bytes": len(data), "sha256": digest}
    payload = {"issue": issue, "path": os.fspath(Path(path).expanduser()), "filename": filename, "sha256": digest}
    return JiraAction(JIRA_CONNECTOR, JIRA_OP_ATTACH, issue, preview, payload=payload)


# ---------------------------------------------------------------- execution


def _str_id(value: Any, what: str) -> str:
    if value is None or isinstance(value, bool) or not str(value):
        raise JiraResponseError(f"Jira response lacks a {what}")
    return str(value)


class JiraExecutor:
    """Run planned Jira actions against a client. Called by the gate only after the policy check, with --apply."""

    def __init__(self, client: JiraApi) -> None:
        self._client = client

    def __call__(self, action: PlannedAction) -> ActionOutcome:
        if not isinstance(action, JiraAction):
            raise JiraError("Not a Jira action")
        handler = {
            JIRA_OP_COMMENT: self._comment,
            JIRA_OP_CREATE: self._create,
            JIRA_OP_UPDATE: self._update,
            JIRA_OP_TRANSITION: self._transition,
            JIRA_OP_ATTACH: self._attach,
        }.get(action.operation)
        if handler is None:
            raise JiraError(f"Unsupported Jira operation: {action.operation}")
        return handler(action.payload)

    # -- comment
    def _find_duplicate_comment(self, issue: str, payload: Mapping[str, Any]) -> str | None:
        guard = payload["guard"]
        if guard == "off":
            return None
        marker = f"{JIRA_IDEMPOTENCY_COMMENT_MARKER}{payload['key']}" if guard == "key" else None
        first = self._client.list_comments(issue, 0, JIRA_COMMENT_PAGE_SIZE)
        total = first.get("total")
        start = max(0, total - JIRA_COMMENT_SCAN_MAX) if isinstance(total, int) else 0
        page = first if start == 0 else self._client.list_comments(issue, start, JIRA_COMMENT_PAGE_SIZE)
        scanned = 0
        while True:
            comments = page.get("comments")
            if not isinstance(comments, list):
                raise JiraResponseError("Unexpected comment list response")
            for comment in comments:
                text = comment.get("body") if isinstance(comment, dict) else None
                if isinstance(text, str) and ((marker in text.splitlines()) if marker else (text == payload["body"])):
                    return _str_id(comment.get("id"), "comment id")
            scanned += len(comments)
            if (
                not comments
                or start + scanned >= (total if isinstance(total, int) else 0)
                or scanned >= JIRA_COMMENT_SCAN_MAX
            ):
                return None
            page = self._client.list_comments(issue, start + scanned, JIRA_COMMENT_PAGE_SIZE)

    def _comment(self, payload: Mapping[str, Any]) -> ActionOutcome:
        issue, body = payload["issue"], payload["body"]
        existing = self._find_duplicate_comment(issue, payload)
        if existing:
            return ActionOutcome(after={"issue": issue, "comment_id": existing, "deduplicated": True})
        comment_id = _str_id(self._client.add_comment(issue, body).get("id"), "comment id")
        after = {"issue": issue, "comment_id": comment_id, "body_length": len(body), "body_sha256": _sha256(body)}
        return ActionOutcome(after=after, undo={"delete_comment": {"issue": issue, "comment_id": comment_id}})

    # -- create
    def _create(self, payload: Mapping[str, Any]) -> ActionOutcome:
        fields = dict(payload["fields"])
        if payload["key"]:
            jql = f'project = "{payload["project"]}" AND labels = "{idempotency_label(payload["key"])}"'
            found = self._client.search_issue_keys(jql, 1)
            if found:
                return ActionOutcome(after={"issue_key": found[0], "deduplicated": True})
        created = self._client.create_issue(fields)
        issue_key = _str_id(created.get("key"), "issue key")
        after = {"issue_key": issue_key, "issue_id": _str_id(created.get("id"), "issue id")}
        return ActionOutcome(after=after, undo={"delete_issue": issue_key})

    # -- update
    def _update(self, payload: Mapping[str, Any]) -> ActionOutcome:
        issue = payload["issue"]
        self._client.update_issue(issue, dict(payload["fields"]), dict(payload["update"]))
        names = sorted({*payload["fields"], *payload["update"]})
        return ActionOutcome(after={"issue": issue, "fields": names})

    # -- transition
    @staticmethod
    def _match_transition(transitions: list[dict[str, Any]], wanted: str) -> dict[str, Any] | None:
        folded = wanted.casefold()
        by_id = [t for t in transitions if str(t.get("id")) == wanted]
        if by_id:
            return by_id[0]
        by_name = [
            t
            for t in transitions
            if str(t.get("name", "")).casefold() == folded
            or str((t.get("to") or {}).get("name", "")).casefold() == folded
        ]
        if len(by_name) > 1:
            raise JiraTransitionError("Transition name is ambiguous; use the numeric transition id")
        return by_name[0] if by_name else None

    def _status_name(self, issue: str) -> str | None:
        fields = self._client.get_issue(issue, _TRANSITION_STATUS_FIELDS).get("fields")
        status = fields.get("status") if isinstance(fields, dict) else None
        name = status.get("name") if isinstance(status, dict) else None
        return name if isinstance(name, str) else None

    def _transition(self, payload: Mapping[str, Any]) -> ActionOutcome:
        issue, wanted = payload["issue"], payload["to"]
        current = self._status_name(issue)
        match = self._match_transition(self._client.get_transitions(issue), wanted)
        reached = (match.get("to") or {}).get("name") if match else None
        for status in (wanted, reached):
            if current is not None and isinstance(status, str) and current.casefold() == status.casefold():
                return ActionOutcome(after={"issue": issue, "status": current, "deduplicated": True})
        if match is None:
            raise JiraTransitionError("No available transition matches the request")
        transition_id = _str_id(match.get("id"), "transition id")
        self._client.transition_issue(issue, transition_id, dict(payload["fields"]))
        target = (match.get("to") or {}).get("name")
        after: dict[str, Any] = {"issue": issue, "transition_id": transition_id}
        if isinstance(target, str):
            after["status"] = target
        undo = {"transition_back_to": current} if current else None
        return ActionOutcome(after=after, undo=undo)

    # -- attachment
    def _same_content(self, attachment_id: str, data: bytes) -> bool:
        """True only when the existing attachment's bytes are verified identical; unverifiable means upload."""
        try:
            existing = self._client.download_attachment(attachment_id, JIRA_ATTACHMENT_MAX_BYTES)
        except JiraError:
            return False
        return _sha256(existing) == _sha256(data)

    def _attach(self, payload: Mapping[str, Any]) -> ActionOutcome:
        issue, filename = payload["issue"], payload["filename"]
        data = read_regular_file(payload["path"], JIRA_ATTACHMENT_MAX_BYTES)
        if _sha256(data) != payload["sha256"]:
            raise JiraAttachmentChangedError("The file changed after the dry-run preview; rerun to review it")
        listed = self._client.get_issue(issue, ("attachment",)).get("fields")
        existing = listed.get("attachment") if isinstance(listed, dict) else None
        for item in existing if isinstance(existing, list) else []:
            if not (isinstance(item, dict) and item.get("filename") == filename and item.get("size") == len(data)):
                continue
            attachment_id = _str_id(item.get("id"), "attachment id")
            if self._same_content(attachment_id, data):
                after = {
                    "issue": issue,
                    "attachment_id": attachment_id,
                    "deduplicated": True,
                    "skipped": True,
                    "skip_reason": "identical_attachment_exists",
                }
                return ActionOutcome(after=after)
        created = self._client.add_attachment(issue, filename, data)
        if not created or not isinstance(created[0], dict):
            raise JiraResponseError("Jira returned no attachment")
        attachment_id = _str_id(created[0].get("id"), "attachment id")
        after = {
            "issue": issue,
            "attachment_id": attachment_id,
            "filename_sha256": _sha256(filename),
            "size_bytes": len(data),
            "sha256": payload["sha256"],
        }
        return ActionOutcome(after=after, undo={"delete_attachment": attachment_id})


def build_executor(client: JiraClient) -> JiraExecutor:
    return JiraExecutor(client)
