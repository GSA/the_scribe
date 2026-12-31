"""The small Gmail surface the cleanup engine needs.

The shared Google write-OAuth and Gmail HTTP client lives in the email connector (the_scribe#11c1). The engine only
depends on this interface so it can be tested with fakes and wired to that client without a second HTTP stack.
`get_messages` must fetch metadata only (label IDs and the sender's domain): never subjects or bodies.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class GmailLabel:
    id: str
    name: str


@dataclass(frozen=True)
class MessageInfo:
    id: str
    label_ids: frozenset[str]
    sender_domain: str | None = None


class GmailClient(Protocol):
    def list_labels(self) -> list[GmailLabel]: ...

    def search_message_ids(self, query: str, limit: int) -> list[str]:
        """Return up to `limit` matching message IDs (newest first), following pagination as needed."""
        ...

    def get_messages(self, ids: Sequence[str]) -> list[MessageInfo]: ...

    def batch_modify(
        self, ids: Sequence[str], *, add_label_ids: Sequence[str], remove_label_ids: Sequence[str]
    ) -> None:
        """Add and remove label IDs on messages (`users.messages.batchModify`; never a permanent delete)."""
        ...
