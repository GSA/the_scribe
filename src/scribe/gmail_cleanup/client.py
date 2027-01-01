"""Thin adapter from the shared `scribe.gmail_client.GmailClient` to what the cleanup engine needs.

It adds no HTTP of its own. Message reads are metadata-only (label IDs and the sender's domain): the shared client's
`get_message_metadata` never requests subjects, snippets or bodies.
"""

from __future__ import annotations

import email.utils
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from scribe.config import google_credentials_path
from scribe.constants import GMAIL_BATCH_MODIFY_MAX
from scribe.errors import ConfigError
from scribe.gmail_client import SCOPES_LABELS, SCOPES_MODIFY, GmailClient
from scribe.google_http import GoogleApiError, Transport, UrllibTransport
from scribe.google_oauth import AccessTokenProvider, load_google_credentials, scopes_satisfy


@dataclass(frozen=True)
class GmailLabel:
    id: str
    name: str


@dataclass(frozen=True)
class MessageInfo:
    id: str
    label_ids: frozenset[str]
    sender_domain: str | None = None


def default_transport() -> Transport:
    return UrllibTransport()


def _sender_domain(message: Mapping) -> str | None:
    for header in (message.get("payload") or {}).get("headers") or []:
        if str(header.get("name", "")).casefold() == "from":
            address = email.utils.parseaddr(str(header.get("value", "")))[1]
            domain = address.rpartition("@")[2].strip().lower()
            return domain or None
    return None


class CleanupGmail:
    """Label listing, search, metadata fetch and label changes over the shared client."""

    def __init__(self, client: GmailClient) -> None:
        self._client = client

    def list_labels(self) -> list[GmailLabel]:
        return [GmailLabel(str(item["id"]), str(item["name"])) for item in self._client.list_labels()]

    def search_message_ids(self, query: str, limit: int) -> list[str]:
        """Up to `limit` matching message IDs (newest first), following pagination."""
        ids: list[str] = []
        for stub in self._client.iter_messages(query, max_results=min(limit, 500)):
            ids.append(stub["id"])
            if len(ids) >= limit:
                break
        return ids

    def get_messages(self, ids: Sequence[str]) -> list[MessageInfo]:
        """Metadata for each ID; messages deleted since the search are left out."""
        found: list[MessageInfo] = []
        for message_id in ids:
            try:
                message = self._client.get_message_metadata(message_id)
            except GoogleApiError as exc:
                if exc.status == 404:
                    continue
                raise
            found.append(MessageInfo(message_id, frozenset(message.get("labelIds") or ()), _sender_domain(message)))
        return found

    def batch_modify(
        self, ids: Sequence[str], *, add_label_ids: Sequence[str], remove_label_ids: Sequence[str]
    ) -> None:
        """Add and remove label IDs (`users.messages.batchModify`; never a permanent delete)."""
        for start in range(0, len(ids), GMAIL_BATCH_MODIFY_MAX):
            self._client.batch_modify_messages(
                ids[start : start + GMAIL_BATCH_MODIFY_MAX],
                add_labels=add_label_ids,
                remove_labels=remove_label_ids,
            )


def build_cleanup_client(
    environ: Mapping[str, str], credentials_path: str | None = None, transport: Transport | None = None
) -> CleanupGmail:
    """Load the write credentials and require label-modify scopes before any network call."""
    credentials = load_google_credentials(google_credentials_path(credentials_path, environ))
    for needed in (SCOPES_MODIFY, SCOPES_LABELS):
        if not scopes_satisfy(credentials.scopes, needed):
            raise ConfigError(f"Google credentials lack a Gmail scope required for cleanup (any of: {sorted(needed)})")
    transport = transport or default_transport()
    return CleanupGmail(GmailClient(AccessTokenProvider(credentials, transport), transport))
