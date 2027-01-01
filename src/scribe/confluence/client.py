"""Confluence REST client over an injectable transport (tests substitute an in-memory fake)."""

from __future__ import annotations

import base64
import json
import mimetypes
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import quote, urlencode

from scribe.confluence.credentials import ConfluenceCredentials
from scribe.confluence.errors import ConfluenceError, VersionConflict
from scribe.constants import CONFLUENCE_HTTP_TIMEOUT_SECONDS, CONFLUENCE_RESPONSE_MAX_BYTES

_PAGE_EXPAND = "version,space,body.storage"


class UpstreamStatus(ConfluenceError):
    """A non-2xx response. Only the status is kept: response text may carry page content."""

    def __init__(self, status: int) -> None:
        super().__init__(f"Confluence returned HTTP {status}")
        self.status = status


class Transport(Protocol):
    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        data: bytes | None = None,
        content_type: str | None = None,
    ) -> Any: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:  # never forward credentials to another location
        return None


class HttpTransport:
    def __init__(self, credentials: ConfluenceCredentials, timeout: float = CONFLUENCE_HTTP_TIMEOUT_SECONDS) -> None:
        self._base = credentials.base_url
        self._timeout = timeout
        if credentials.username:
            raw = f"{credentials.username}:{credentials.token}".encode()
            self._auth = "Basic " + base64.b64encode(raw).decode("ascii")
        else:
            self._auth = f"Bearer {credentials.token}"
        self._opener = urllib.request.build_opener(_NoRedirect)

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        data: bytes | None = None,
        content_type: str | None = None,
    ) -> Any:
        url = self._base + path + (f"?{urlencode(params)}" if params else "")
        headers = {"Authorization": self._auth, "Accept": "application/json"}
        if json_body is not None:
            data, content_type = json.dumps(json_body).encode("utf-8"), "application/json"
        if content_type:
            headers["Content-Type"] = content_type
        if data is not None and content_type and content_type.startswith("multipart/"):
            headers["X-Atlassian-Token"] = "no-check"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)  # noqa: S310 - scheme validated
        try:
            with self._opener.open(req, timeout=self._timeout) as response:
                raw = response.read(CONFLUENCE_RESPONSE_MAX_BYTES + 1)
        except urllib.error.HTTPError as exc:
            status = exc.code
            exc.close()
            raise UpstreamStatus(status) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ConfluenceError(f"Cannot reach Confluence: {type(exc).__name__}") from None
        if len(raw) > CONFLUENCE_RESPONSE_MAX_BYTES:
            raise ConfluenceError("Confluence response is too large")
        try:
            return json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            raise ConfluenceError("Confluence returned a non-JSON response") from None


@dataclass(frozen=True)
class Page:
    page_id: str
    title: str
    space: str
    version: int
    body: str


@dataclass(frozen=True)
class Attachment:
    attachment_id: str
    title: str
    version: int


def _page(payload: Any) -> Page:
    try:
        return Page(
            page_id=str(payload["id"]),
            title=str(payload["title"]),
            space=str(payload["space"]["key"]),
            version=int(payload["version"]["number"]),
            body=str(payload.get("body", {}).get("storage", {}).get("value", "")),
        )
    except KeyError, TypeError, ValueError:
        raise ConfluenceError("Unexpected page response from Confluence") from None


def _attachment(payload: Any) -> Attachment:
    try:
        return Attachment(str(payload["id"]), str(payload["title"]), int(payload["version"]["number"]))
    except KeyError, TypeError, ValueError:
        raise ConfluenceError("Unexpected attachment response from Confluence") from None


def _storage(value: str) -> dict[str, Any]:
    return {"storage": {"value": value, "representation": "storage"}}


def multipart(filename: str, data: bytes, comment: str | None = None) -> tuple[bytes, str]:
    boundary = f"scribe-{uuid.uuid4().hex}"
    mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    head = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: {mime}\r\n\r\n"
    ).encode()
    tail = b"\r\n"
    if comment:
        tail += (f'--{boundary}\r\nContent-Disposition: form-data; name="comment"\r\n\r\n{comment}\r\n').encode()
    tail += f"--{boundary}--\r\n".encode()
    return head + data + tail, f"multipart/form-data; boundary={boundary}"


class ConfluenceClient:
    def __init__(self, transport: Transport) -> None:
        self._t = transport

    def get_page(self, page_id: str) -> Page:
        return _page(
            self._t.request("GET", f"/rest/api/content/{quote(page_id, safe='')}", params={"expand": _PAGE_EXPAND})
        )

    def current_user(self) -> dict[str, Any]:
        """The authenticated account (read-only); used by `scribe auth status`."""
        result = self._t.request("GET", "/rest/api/user/current")
        return result if isinstance(result, dict) else {}

    def find_pages(self, space: str, title: str) -> list[Page]:
        params = {"spaceKey": space, "title": title, "type": "page", "expand": _PAGE_EXPAND}
        results = self._t.request("GET", "/rest/api/content", params=params).get("results", [])
        return [_page(item) for item in results]

    def create_page(self, space: str, title: str, body: str, parent_id: str | None) -> Page:
        payload: dict[str, Any] = {"type": "page", "title": title, "space": {"key": space}, "body": _storage(body)}
        if parent_id:
            payload["ancestors"] = [{"id": parent_id}]
        return _page(self._t.request("POST", "/rest/api/content", params={"expand": _PAGE_EXPAND}, json_body=payload))

    def update_page(self, page_id: str, title: str, body: str, new_version: int) -> Page:
        payload = {
            "id": page_id,
            "type": "page",
            "title": title,
            "version": {"number": new_version},
            "body": _storage(body),
        }
        try:
            result = self._t.request(
                "PUT",
                f"/rest/api/content/{quote(page_id, safe='')}",
                params={"expand": _PAGE_EXPAND},
                json_body=payload,
            )
        except UpstreamStatus as exc:
            if exc.status == 409:
                raise VersionConflict("The page changed while the update was in flight; re-read and retry") from None
            raise
        return _page(result)

    def find_attachment(self, page_id: str, filename: str) -> Attachment | None:
        results = self._t.request(
            "GET", f"/rest/api/content/{quote(page_id, safe='')}/child/attachment", params={"filename": filename}
        ).get("results", [])
        found = [_attachment(item) for item in results if item.get("title") == filename]
        return found[0] if found else None

    def upload_attachment(
        self, page_id: str, filename: str, data: bytes, existing: Attachment | None, comment: str | None = None
    ) -> Attachment:
        path = f"/rest/api/content/{quote(page_id, safe='')}/child/attachment"
        if existing:
            path += f"/{quote(existing.attachment_id, safe='')}/data"
        body, content_type = multipart(filename, data, comment)
        result = self._t.request("POST", path, data=body, content_type=content_type)
        if not existing:  # creation responds with a result list; a data update responds with the attachment itself
            items = result.get("results", [])
            if len(items) != 1:
                raise ConfluenceError("Unexpected attachment response from Confluence")
            result = items[0]
        return _attachment(result)
