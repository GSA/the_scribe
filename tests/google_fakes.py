"""Fake HTTP transport for Google client tests. No network; all identifiers are synthetic."""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Callable
from typing import Any

from scribe.gmail_cleanup.client import CleanupGmail
from scribe.gmail_client import GmailClient
from scribe.google_http import HttpRequest, HttpResponse
from scribe.google_oauth import AccessTokenProvider, GoogleCredentials

Responder = Callable[[HttpRequest], HttpResponse]


def json_response(status: int, payload: Any, headers: dict[str, str] | None = None) -> HttpResponse:
    return HttpResponse(status=status, headers=headers or {}, body=json.dumps(payload).encode("utf-8"))


def token_response(token: str = "synthetic-access-1", expires_in: int = 3600, scope: str | None = None) -> HttpResponse:
    payload: dict[str, Any] = {"access_token": token, "expires_in": expires_in, "token_type": "Bearer"}
    if scope is not None:
        payload["scope"] = scope
    return json_response(200, payload)


class FakeTransport:
    """Plays queued responses (or callables) in order and records every request."""

    def __init__(self, *responses: HttpResponse | Responder | Exception) -> None:
        self.queue = list(responses)
        self.requests: list[HttpRequest] = []

    def __call__(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        if not self.queue:
            raise AssertionError(f"Unexpected request: {request.method} {request.url}")
        item = self.queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item(request) if callable(item) else item

    def api_requests(self) -> list[HttpRequest]:
        return [r for r in self.requests if "oauth2" not in r.url]


SYSTEM_LABELS = [{"id": i, "name": i.title()} for i in ("INBOX", "UNREAD", "TRASH", "STARRED", "IMPORTANT")]
USER_LABELS = [
    {"id": "Label_1", "name": "Keep-Forever"},
    {"id": "Label_2", "name": "Receipts"},
    {"id": "Label_3", "name": "Cleaned"},
]


class FakeGmailService:
    """In-memory Gmail REST service behind the shared client's transport. Synthetic senders and made-up IDs only.

    `messages` maps an ID to (label IDs, sender domain). `matches(query)` returns the IDs a search would find.
    """

    def __init__(self, messages: dict[str, tuple[set[str], str | None]], matches: Callable[[str], list[str]]) -> None:
        self.labels = {m: set(labels) for m, (labels, _) in messages.items()}
        self.domains = {m: domain for m, (_, domain) in messages.items()}
        self.matches = matches
        self.queries: list[str] = []
        self.modifications: list[tuple[list[str], list[str], list[str]]] = []
        self.fail_on_call: int | None = None
        self.requests: list[HttpRequest] = []
        self.page_size: int | None = None  # force pagination when set

    def __call__(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        url = urllib.parse.urlsplit(request.url)
        query = urllib.parse.parse_qs(url.query)
        path = url.path.removeprefix("/gmail/v1/users/me/")
        if url.netloc == "oauth2.googleapis.com":
            return token_response(scope="https://www.googleapis.com/auth/gmail.modify")
        if request.method == "GET" and path == "labels":
            return json_response(200, {"labels": [*SYSTEM_LABELS, *USER_LABELS]})
        if request.method == "GET" and path == "messages":
            return self._search(query)
        if request.method == "GET" and path.startswith("messages/"):
            return self._get(path.removeprefix("messages/"))
        if request.method == "POST" and path == "messages/batchModify":
            return self._batch_modify(json.loads(request.body))
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    def _search(self, query: dict[str, list[str]]) -> HttpResponse:
        self.queries.append(query["q"][0])
        found = self.matches(query["q"][0])
        start = int(query.get("pageToken", ["0"])[0])
        size = min(int(query["maxResults"][0]), self.page_size or 10_000)
        page: dict[str, Any] = {"messages": [{"id": i, "threadId": f"t-{i}"} for i in found[start : start + size]]}
        if start + size < len(found):
            page["nextPageToken"] = str(start + size)
        return json_response(200, page)

    def _get(self, message_id: str) -> HttpResponse:
        if message_id not in self.labels:
            return json_response(404, {"error": {"status": "NOT_FOUND"}})
        headers = (
            [{"name": "From", "value": f"Sender <news@{self.domains[message_id]}>"}] if self.domains[message_id] else []
        )
        return json_response(
            200, {"id": message_id, "labelIds": sorted(self.labels[message_id]), "payload": {"headers": headers}}
        )

    def _batch_modify(self, payload: dict[str, Any]) -> HttpResponse:
        if self.fail_on_call is not None and len(self.modifications) + 1 == self.fail_on_call:
            return json_response(403, {"error": {"errors": [{"reason": "forbidden"}], "message": "private text"}})
        ids, add, remove = payload["ids"], payload["addLabelIds"], payload["removeLabelIds"]
        self.modifications.append((list(ids), list(add), list(remove)))
        for i in ids:
            self.labels[i] |= set(add)
            self.labels[i] -= set(remove)
        return HttpResponse(status=204, headers={}, body=b"")

    def client(self) -> CleanupGmail:
        creds = GoogleCredentials(
            "synthetic-client", "synthetic-secret", "synthetic-refresh", frozenset({MODIFY_SCOPE})
        )
        return CleanupGmail(GmailClient(AccessTokenProvider(creds, self), self, sleep=lambda _: None))


MODIFY_SCOPE = "https://www.googleapis.com/auth/gmail.modify"
