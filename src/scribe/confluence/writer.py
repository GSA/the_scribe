"""Confluence page and attachment plans plus the executor that applies them (always through `run_gate`).

Scope is checked before any network call. A page is only touched when its real space (read from Confluence) equals
the requested, allowlisted space. Updates are version-checked twice: against `--expected-version` when given, and
again just before the write, so a page edited between planning and applying is refused, never overwritten.
"""

from __future__ import annotations

import difflib
import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

from scribe.confluence.client import Attachment, ConfluenceClient, Page
from scribe.confluence.errors import ConfluenceError, VersionConflict
from scribe.confluence.markup import prepare_body
from scribe.constants import (
    CONFLUENCE_CONNECTOR,
    CONFLUENCE_DIFF_MAX_LINES,
    CONFLUENCE_MAX_ATTACHMENT_BYTES,
    METADATA_MAX_STRING,
)
from scribe.errors import PolicyRefusal
from scribe.gate import ActionOutcome, PlannedAction
from scribe.policy import Policy

OP_CREATE = "page.create"
OP_UPDATE = "page.update"
OP_ATTACH = "attachment.upload"

_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_FILENAME_BAD = re.compile(r'[\x00-\x1f\x7f/\\"]')
_TAG_BREAK = re.compile(r">\s*<")
_LINE_MAX = 200


@dataclass(frozen=True)
class ConfluenceAction(PlannedAction):
    payload: Any = field(default=None, repr=False, compare=False)


def sha256(data: bytes | str) -> str:
    return hashlib.sha256(data.encode("utf-8") if isinstance(data, str) else data).hexdigest()


def _digests(prefix: str, value: str) -> dict[str, Any]:
    return {f"{prefix}_sha256": sha256(value), f"{prefix}_length": len(value.encode("utf-8"))}


def _check_id(value: str, what: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ConfluenceError(f"{what} must be a numeric or simple identifier")
    return value


def diff_preview(old: str, new: str) -> tuple[list[str], bool]:
    """Unified diff of two storage bodies, split at tag boundaries, bounded in lines and line length."""

    def lines(text: str) -> list[str]:
        return _TAG_BREAK.sub(">\n<", text).splitlines()

    raw = list(difflib.unified_diff(lines(old), lines(new), "current", "proposed", n=1, lineterm=""))
    clipped = [line if len(line) <= _LINE_MAX else line[: _LINE_MAX - 1] + "…" for line in raw]
    return clipped[:CONFLUENCE_DIFF_MAX_LINES], len(clipped) > CONFLUENCE_DIFF_MAX_LINES


def _short(text: str) -> str:
    return text if len(text) <= METADATA_MAX_STRING else text[: METADATA_MAX_STRING - 1] + "…"


class ConfluenceWriter:
    def __init__(self, client: ConfluenceClient, policy: Policy) -> None:
        self.client = client
        self.policy = policy

    def _owned_page(self, page_id: str, space: str) -> Page:
        page = self.client.get_page(_check_id(page_id, "Page id"))
        if page.space != space:
            raise PolicyRefusal(f"Page {page_id} is not in the requested space {space!r}")
        self.policy.check_confluence_space(page.space)
        return page

    def plan_create(
        self, space: str, title: str, body: str, fmt: str, parent_id: str | None = None
    ) -> ConfluenceAction:
        self.policy.check_confluence_space(space)
        title = title.strip()
        if not title or len(title) > 255 or "\n" in title or "\r" in title:
            raise ConfluenceError("Title must be one non-empty line of at most 255 characters")
        storage = prepare_body(body, fmt)
        if parent_id is not None:
            self._owned_page(parent_id, space)
        if self.client.find_pages(space, title):
            raise ConfluenceError(f"A page with that title already exists in space {space!r}; use update")
        preview = {
            "space": space,
            "title": _short(title),
            "parent_id": parent_id,
            "new_version": 1,
            **_digests("body", storage),
        }
        payload = {"space": space, "title": title, "body": storage, "parent_id": parent_id}
        return ConfluenceAction(CONFLUENCE_CONNECTOR, OP_CREATE, f"space:{space}", preview, (space,), None, payload)

    def plan_update(
        self,
        space: str,
        page_id: str,
        body: str | None,
        fmt: str,
        title: str | None = None,
        expected_version: int | None = None,
    ) -> ConfluenceAction | None:
        """Return the plan, or None when nothing would change. Raises VersionConflict on a stale expectation."""
        self.policy.check_confluence_space(space)
        if body is None and title is None:
            raise ConfluenceError("Nothing to update: give a body, a title, or both")
        page = self._owned_page(page_id, space)
        if expected_version is not None and expected_version != page.version:
            raise VersionConflict(
                f"Page {page.page_id} is at version {page.version}, not the expected {expected_version}"
            )
        new_title = page.title if title is None else title.strip()
        if not new_title or len(new_title) > 255 or "\n" in new_title or "\r" in new_title:
            raise ConfluenceError("Title must be one non-empty line of at most 255 characters")
        new_body = page.body if body is None else prepare_body(body, fmt)
        if new_body == page.body and new_title == page.title:
            return None
        diff, truncated = diff_preview(page.body, new_body)
        preview = {
            "space": page.space,
            "page_id": page.page_id,
            "previous_version": page.version,
            "new_version": page.version + 1,
            "title_changed": new_title != page.title,
            **_digests("body", new_body),
            "diff": diff,
            "diff_truncated": truncated,
        }
        before = {
            "page_id": page.page_id,
            "space": page.space,
            "version": page.version,
            "title_sha256": sha256(page.title),
            **_digests("body", page.body),
        }
        payload = {"space": space, "title": new_title, "body": new_body, "version": page.version}
        return ConfluenceAction(CONFLUENCE_CONNECTOR, OP_UPDATE, page.page_id, preview, (page.space,), before, payload)

    def plan_attach(
        self, space: str, page_id: str, filename: str, data: bytes, comment: str | None = None
    ) -> ConfluenceAction:
        self.policy.check_confluence_space(space)
        if not filename or len(filename) > 255 or _FILENAME_BAD.search(filename) or filename in {".", ".."}:
            raise ConfluenceError("Attachment file name must be a plain name of at most 255 characters")
        if not data:
            raise ConfluenceError("Attachment is empty")
        if len(data) > CONFLUENCE_MAX_ATTACHMENT_BYTES:
            raise ConfluenceError(f"Attachment exceeds {CONFLUENCE_MAX_ATTACHMENT_BYTES} bytes")
        page = self._owned_page(page_id, space)
        existing = self.client.find_attachment(page.page_id, filename)
        preview = {
            "space": page.space,
            "page_id": page.page_id,
            "filename": _short(filename),
            "size_bytes": len(data),
            "file_sha256": sha256(data),
            "replaces_attachment_id": existing.attachment_id if existing else None,
            "new_attachment_version": existing.version + 1 if existing else 1,
        }
        payload = {"space": space, "filename": filename, "data": data, "comment": comment}
        return ConfluenceAction(CONFLUENCE_CONNECTOR, OP_ATTACH, page.page_id, preview, (page.space,), None, payload)

    def execute(self, action: PlannedAction) -> ActionOutcome:
        payload = getattr(action, "payload", None)
        if payload is None:
            raise ConfluenceError("Action carries no payload")
        if action.operation == OP_CREATE:
            return self._create(payload)
        if action.operation == OP_UPDATE:
            return self._update(action, payload)
        if action.operation == OP_ATTACH:
            return self._attach(action, payload)
        raise ConfluenceError(f"Unknown operation {action.operation!r}")

    def _create(self, payload: dict[str, Any]) -> ActionOutcome:
        page = self.client.create_page(payload["space"], payload["title"], payload["body"], payload["parent_id"])
        if page.space != payload["space"]:
            raise ConfluenceError("Created page landed in an unexpected space")
        after = {
            "page_id": page.page_id,
            "space": page.space,
            "version": page.version,
            "title_sha256": sha256(page.title),
            **_digests("body", payload["body"]),
        }
        return ActionOutcome(after=after, undo={"trash_page_id": page.page_id})

    def _update(self, action: PlannedAction, payload: dict[str, Any]) -> ActionOutcome:
        current = self._owned_page(action.target_id, payload["space"])  # fresh read: the lock check
        if current.version != payload["version"]:
            raise VersionConflict(
                f"Page {current.page_id} changed from version {payload['version']} to {current.version}"
            )
        page = self.client.update_page(current.page_id, payload["title"], payload["body"], current.version + 1)
        after = {
            "page_id": page.page_id,
            "space": page.space,
            "previous_version": current.version,
            "version": page.version,
            "title_sha256": sha256(page.title),
            **_digests("body", payload["body"]),
        }
        return ActionOutcome(after=after, undo={"page_id": page.page_id, "restore_version": current.version})

    def _attach(self, action: PlannedAction, payload: dict[str, Any]) -> ActionOutcome:
        page = self._owned_page(action.target_id, payload["space"])
        existing: Attachment | None = self.client.find_attachment(page.page_id, payload["filename"])
        result = self.client.upload_attachment(
            page.page_id, payload["filename"], payload["data"], existing, payload["comment"]
        )
        after = {
            "page_id": page.page_id,
            "attachment_id": result.attachment_id,
            "version": result.version,
            "filename_sha256": sha256(payload["filename"]),
            "size_bytes": len(payload["data"]),
            "file_sha256": sha256(payload["data"]),
        }
        undo: dict[str, Any] = (
            {"attachment_id": result.attachment_id, "restore_version": existing.version}
            if existing
            else {"delete_attachment_id": result.attachment_id}
        )
        return ActionOutcome(after=after, undo=undo)
