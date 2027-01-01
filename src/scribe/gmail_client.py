"""Gmail REST client over an injected transport (shared by the email writer and the Gmail cleanup engine).

Every call states the scopes that permit it and fails closed before any request when the credentials lack them.
Errors carry status and Google's short reason only. Calls that are not idempotent (send, create) are never retried
after a server error, so a flaky response cannot duplicate a message or draft.
"""

from __future__ import annotations

import base64
import email.utils
import json
import re
import time
import urllib.parse
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any

from scribe.constants import (
    GMAIL_API_BASE,
    GMAIL_BATCH_MODIFY_MAX,
    GMAIL_SCOPE_COMPOSE,
    GMAIL_SCOPE_LABELS,
    GMAIL_SCOPE_MODIFY,
    GMAIL_SCOPE_SEND,
    GOOGLE_MAX_ATTEMPTS,
    GOOGLE_RETRY_AFTER_MAX_SECONDS,
)
from scribe.google_http import GoogleApiError, HttpRequest, HttpResponse, Transport, check_google_url
from scribe.google_oauth import AccessTokenProvider

_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_API = f"{GMAIL_API_BASE}/gmail/v1/users/me"

SCOPES_DRAFT = (GMAIL_SCOPE_COMPOSE, GMAIL_SCOPE_MODIFY)
SCOPES_SEND = (GMAIL_SCOPE_SEND, GMAIL_SCOPE_COMPOSE, GMAIL_SCOPE_MODIFY)
SCOPES_MODIFY = (GMAIL_SCOPE_MODIFY,)
SCOPES_LABELS = (GMAIL_SCOPE_LABELS, GMAIL_SCOPE_MODIFY)
METADATA_FIELDS = "id,labelIds,internalDate,payload/headers"


def base64url_message(message: bytes) -> str:
    """Encode an RFC 5322 message as the unpadded base64url `raw` string Gmail expects."""
    return base64.urlsafe_b64encode(message).decode("ascii").rstrip("=")


def _safe_id(value: str, what: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ValueError(f"Not a valid Gmail {what} id")
    return value


def _error_reason(response: HttpResponse) -> str:
    try:
        payload = json.loads(response.body.decode("utf-8"))
        error = payload["error"]
        reasons = error.get("errors") or []
        candidate = reasons[0].get("reason") if reasons else error.get("status")
    except UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, AttributeError, IndexError:
        return "http-error"
    return candidate if isinstance(candidate, str) and 0 < len(candidate) < 64 else "http-error"


def _retry_after(response: HttpResponse, now: float) -> float | None:
    """Seconds to wait from a `Retry-After` header (delay-seconds or HTTP-date), clamped; None when absent or bad."""
    for key, value in response.headers.items():
        if key.lower() != "retry-after":
            continue
        try:
            seconds = float(value)
        except ValueError:
            try:
                parsed = email.utils.parsedate_to_datetime(value)
            except TypeError, ValueError:
                return None
            seconds = parsed.timestamp() - now
        return max(0.0, min(seconds, GOOGLE_RETRY_AFTER_MAX_SECONDS)) if seconds == seconds else None
    return None


class GmailClient:
    def __init__(
        self,
        tokens: AccessTokenProvider,
        transport: Transport,
        *,
        sleep: Callable[[float], None] | None = None,
        max_attempts: int = GOOGLE_MAX_ATTEMPTS,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._tokens = tokens
        self._transport = transport
        self._sleep = sleep or time.sleep
        self._max_attempts = max_attempts
        self._wall_clock = wall_clock

    # -- request core -----------------------------------------------------------------------------------------

    def _call(
        self,
        method: str,
        path: str,
        scopes: Sequence[str],
        *,
        query: Mapping[str, Any] | None = None,
        payload: Any = None,
        idempotent: bool = False,
    ) -> Any:
        url = f"{_API}/{path}"
        if query:
            url += "?" + urllib.parse.urlencode(query, doseq=True)
        check_google_url(url)
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        refreshed = False
        attempt = 0
        while True:
            attempt += 1
            headers = {
                "Authorization": f"Bearer {self._tokens.token(scopes)}",
                "Accept": "application/json",
                **({"Content-Type": "application/json"} if body is not None else {}),
            }
            response = self._transport(HttpRequest(method, url, headers, body))
            if 200 <= response.status < 300:
                return self._decode(response)
            if response.status == 401 and not refreshed:
                refreshed = True
                self._tokens.invalidate()
                attempt -= 1
                continue
            retryable = response.status == 429 or (response.status >= 500 and idempotent)
            if retryable and attempt < self._max_attempts:
                delay = _retry_after(response, self._wall_clock())
                self._sleep(delay if delay is not None else min(2.0 ** (attempt - 1), GOOGLE_RETRY_AFTER_MAX_SECONDS))
                continue
            raise GoogleApiError(
                response.status, _error_reason(response), retry_after=_retry_after(response, self._wall_clock())
            )

    @staticmethod
    def _decode(response: HttpResponse) -> Any:
        if not response.body:
            return {}
        try:
            return json.loads(response.body.decode("utf-8"))
        except UnicodeDecodeError, json.JSONDecodeError:
            raise GoogleApiError(response.status, "malformed-response") from None

    # -- drafts and send ----------------------------------------------------------------------------------------

    def create_draft(self, raw: str) -> dict[str, Any]:
        return self._call("POST", "drafts", SCOPES_DRAFT, payload={"message": {"raw": raw}})

    def get_draft(self, draft_id: str) -> dict[str, Any]:
        return self._call("GET", f"drafts/{_safe_id(draft_id, 'draft')}", SCOPES_DRAFT, idempotent=True)

    def delete_draft(self, draft_id: str) -> dict[str, Any]:
        return self._call("DELETE", f"drafts/{_safe_id(draft_id, 'draft')}", SCOPES_DRAFT, idempotent=True)

    def send_message(self, raw: str) -> dict[str, Any]:
        return self._call("POST", "messages/send", SCOPES_SEND, payload={"raw": raw})

    # -- messages and labels ------------------------------------------------------------------------------------

    def get_message(self, message_id: str, *, fmt: str = "metadata") -> dict[str, Any]:
        return self._call(
            "GET",
            f"messages/{_safe_id(message_id, 'message')}",
            SCOPES_MODIFY,
            query={"format": fmt},
            idempotent=True,
        )

    def get_message_metadata(self, message_id: str) -> dict[str, Any]:
        """Label IDs, date and the From header only. The `fields` mask keeps subject, snippet and body off the wire."""
        return self._call(
            "GET",
            f"messages/{_safe_id(message_id, 'message')}",
            SCOPES_MODIFY,
            query={"format": "metadata", "metadataHeaders": "From", "fields": METADATA_FIELDS},
            idempotent=True,
        )

    def iter_messages(self, query: str, *, max_results: int = 100, max_pages: int = 100) -> Iterator[dict[str, Any]]:
        """Yield `{id, threadId}` stubs for a Gmail search, following `nextPageToken`."""
        token: str | None = None
        for _ in range(max_pages):
            params: dict[str, Any] = {"q": query, "maxResults": max_results}
            if token:
                params["pageToken"] = token
            page = self._call("GET", "messages", SCOPES_MODIFY, query=params, idempotent=True)
            yield from page.get("messages", [])
            token = page.get("nextPageToken")
            if not token:
                return
        raise GoogleApiError(0, "pagination-limit")  # never present a truncated search as complete

    def modify_message(
        self, message_id: str, *, add_labels: Sequence[str] = (), remove_labels: Sequence[str] = ()
    ) -> dict[str, Any]:
        return self._call(
            "POST",
            f"messages/{_safe_id(message_id, 'message')}/modify",
            SCOPES_MODIFY,
            payload={"addLabelIds": list(add_labels), "removeLabelIds": list(remove_labels)},
            idempotent=True,
        )

    def batch_modify_messages(
        self, message_ids: Sequence[str], *, add_labels: Sequence[str] = (), remove_labels: Sequence[str] = ()
    ) -> dict[str, Any]:
        """`users.messages.batchModify`: add and remove label IDs on up to 1000 messages in one call."""
        if not 0 < len(message_ids) <= GMAIL_BATCH_MODIFY_MAX:
            raise ValueError(f"batchModify takes 1 to {GMAIL_BATCH_MODIFY_MAX} messages")
        return self._call(
            "POST",
            "messages/batchModify",
            SCOPES_MODIFY,
            payload={
                "ids": [_safe_id(i, "message") for i in message_ids],
                "addLabelIds": list(add_labels),
                "removeLabelIds": list(remove_labels),
            },
            idempotent=True,
        )

    def trash_message(self, message_id: str) -> dict[str, Any]:
        return self._call("POST", f"messages/{_safe_id(message_id, 'message')}/trash", SCOPES_MODIFY, idempotent=True)

    def untrash_message(self, message_id: str) -> dict[str, Any]:
        return self._call("POST", f"messages/{_safe_id(message_id, 'message')}/untrash", SCOPES_MODIFY, idempotent=True)

    def list_labels(self) -> list[dict[str, Any]]:
        return self._call("GET", "labels", SCOPES_LABELS, idempotent=True).get("labels", [])

    def create_label(self, name: str) -> dict[str, Any]:
        return self._call("POST", "labels", SCOPES_LABELS, payload={"name": name})
