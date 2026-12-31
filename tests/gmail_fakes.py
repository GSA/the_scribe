"""In-memory Gmail client for cleanup tests. Synthetic data only: example.org senders, made-up IDs."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from scribe.gmail_cleanup.client import GmailLabel, MessageInfo

SYSTEM_LABELS = [GmailLabel(i, i.title()) for i in ("INBOX", "UNREAD", "TRASH", "STARRED", "IMPORTANT")]
USER_LABELS = [
    GmailLabel("Label_1", "Keep-Forever"),
    GmailLabel("Label_2", "Receipts"),
    GmailLabel("Label_3", "Cleaned"),
]


class FakeGmailClient:
    def __init__(self, messages: dict[str, tuple[set[str], str | None]], matches: Callable[[str], list[str]]) -> None:
        self.labels = {m: set(labels) for m, (labels, _) in messages.items()}
        self.domains = {m: domain for m, (_, domain) in messages.items()}
        self.matches = matches
        self.queries: list[str] = []
        self.modifications: list[tuple[list[str], list[str], list[str]]] = []
        self.fail_on_call: int | None = None

    def list_labels(self) -> list[GmailLabel]:
        return [*SYSTEM_LABELS, *USER_LABELS]

    def search_message_ids(self, query: str, limit: int) -> list[str]:
        self.queries.append(query)
        return self.matches(query)[:limit]

    def get_messages(self, ids: Sequence[str]) -> list[MessageInfo]:
        return [MessageInfo(i, frozenset(self.labels[i]), self.domains[i]) for i in ids if i in self.labels]

    def batch_modify(
        self, ids: Sequence[str], *, add_label_ids: Sequence[str], remove_label_ids: Sequence[str]
    ) -> None:
        if self.fail_on_call is not None and len(self.modifications) + 1 == self.fail_on_call:
            raise RuntimeError("synthetic upstream failure with private text")
        self.modifications.append((list(ids), list(add_label_ids), list(remove_label_ids)))
        for i in ids:
            self.labels[i] |= set(add_label_ids)
            self.labels[i] -= set(remove_label_ids)
