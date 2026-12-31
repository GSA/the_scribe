"""Minimal HTTPS transport for Google APIs (stdlib only) and a content-free error type.

Connectors inject a fake `Transport` in tests; production uses `UrllibTransport`, which allows only HTTPS to the
allowlisted Google hosts and never follows redirects (so a bearer token cannot be forwarded elsewhere).
"""

from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from scribe.constants import GOOGLE_ALLOWED_HOSTS, GOOGLE_HTTP_TIMEOUT_SECONDS
from scribe.errors import ScribeError


class GoogleApiError(ScribeError):
    """A failed Google call. Carries status and a short reason only: response bodies may hold message content."""

    def __init__(self, status: int, reason: str, *, retry_after: float | None = None) -> None:
        super().__init__(f"Google API error {status} ({reason})")
        self.status = status
        self.reason = reason
        self.retry_after = retry_after


@dataclass(frozen=True)
class HttpRequest:
    method: str
    url: str
    headers: Mapping[str, str]
    body: bytes | None = field(default=None, repr=False)


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes = field(default=b"", repr=False)


Transport = Callable[[HttpRequest], HttpResponse]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def check_google_url(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in GOOGLE_ALLOWED_HOSTS or parts.username or parts.password:
        raise GoogleApiError(0, "refused-url")


class UrllibTransport:
    """Production transport. Non-2xx responses are returned, not raised; network failures raise `GoogleApiError`."""

    def __init__(self, timeout: float = GOOGLE_HTTP_TIMEOUT_SECONDS) -> None:
        self.timeout = timeout
        self._opener = urllib.request.build_opener(_NoRedirect)

    def __call__(self, request: HttpRequest) -> HttpResponse:
        check_google_url(request.url)
        outgoing = urllib.request.Request(  # noqa: S310 - scheme and host checked above
            request.url, data=request.body, headers=dict(request.headers), method=request.method
        )
        try:
            with self._opener.open(outgoing, timeout=self.timeout) as response:
                return HttpResponse(response.status, dict(response.headers.items()), response.read())
        except urllib.error.HTTPError as exc:
            try:
                return HttpResponse(exc.code, dict(exc.headers.items()), exc.read())
            finally:
                exc.close()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise GoogleApiError(0, "network") from exc
