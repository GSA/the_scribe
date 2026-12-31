"""Fake HTTP transport for Google client tests. No network; all identifiers are synthetic."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from scribe.google_http import HttpRequest, HttpResponse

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
