"""Minimal Jira REST client (v2 JSON, wiki-markup text) for the writer.

Standard library only. It never follows redirects (a redirect could carry credentials to another host), never
retries (POSTs are not idempotent) and keeps upstream response content out of exception messages.
"""

from __future__ import annotations

import json
import secrets
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote, urlencode

from scribe.constants import JIRA_DEPLOYMENT_CLOUD, JIRA_HTTP_TIMEOUT_SECONDS, JIRA_RESPONSE_MAX_BYTES
from scribe.errors import ScribeError
from scribe.jira_credentials import JiraCredentials


class JiraError(ScribeError):
    """Base class for Jira connector failures."""


class JiraInputError(JiraError):
    """The operator's input is unusable (bad key, empty body, unreadable file)."""


class JiraHTTPError(JiraError):
    def __init__(self, status: int) -> None:
        super().__init__(f"Jira returned HTTP {status}")
        self.status = status


class JiraConnectionError(JiraError):
    """The request failed before a response arrived."""


class JiraResponseError(JiraError):
    """The response was oversized or not the JSON that was expected."""


class JiraTransitionError(JiraError):
    """The requested transition is unavailable or ambiguous for the issue."""


class JiraAttachmentChangedError(JiraError):
    """The attachment file differs from what the dry-run previewed."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def build_multipart(filename: str, data: bytes, boundary: str) -> bytes:
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode()
    return head + data + f"\r\n--{boundary}--\r\n".encode()


class JiraClient:
    def __init__(self, credentials: JiraCredentials, *, opener: urllib.request.OpenerDirector | None = None) -> None:
        self._credentials = credentials
        self._opener = opener or urllib.request.build_opener(_NoRedirect)

    def _request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, Any] | None = None,
        body: bytes | None = None,
        content_type: str | None = None,
        extra_headers: Mapping[str, str] | None = None,
        raw_limit: int | None = None,
    ) -> Any:
        creds = self._credentials
        url = f"{creds.base_url}{creds.api_prefix}{path}"
        if query:
            url += "?" + urlencode(query)
        headers = {"Authorization": creds.auth_header, "Accept": "application/json", **dict(creds.headers)}
        if content_type:
            headers["Content-Type"] = content_type
        headers.update(extra_headers or {})
        request = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with self._opener.open(request, timeout=JIRA_HTTP_TIMEOUT_SECONDS) as response:
                raw = response.read((raw_limit or JIRA_RESPONSE_MAX_BYTES) + 1)
        except urllib.error.HTTPError as exc:
            exc.close()
            raise JiraHTTPError(exc.code) from None
        except (urllib.error.URLError, OSError) as exc:
            raise JiraConnectionError(type(exc).__name__) from None
        if len(raw) > (raw_limit or JIRA_RESPONSE_MAX_BYTES):
            raise JiraResponseError("Jira response is too large")
        if raw_limit:
            return raw
        if not raw.strip():
            return None
        try:
            return json.loads(raw)
        except ValueError:
            raise JiraResponseError("Jira response is not JSON") from None

    def _json(self, method: str, path: str, payload: Any, **kw: Any) -> Any:
        body = json.dumps(payload).encode("utf-8")
        return self._request(method, path, body=body, content_type="application/json", **kw)

    @staticmethod
    def _issue_path(key: str) -> str:
        return f"/issue/{quote(key, safe='')}"

    def get_issue(self, key: str, fields: tuple[str, ...]) -> dict[str, Any]:
        result = self._request("GET", self._issue_path(key), query={"fields": ",".join(fields)})
        if not isinstance(result, dict):
            raise JiraResponseError("Unexpected issue response")
        return result

    def get_myself(self) -> dict[str, Any]:
        """The authenticated account (read-only); used by `scribe auth status`."""
        return self._expect_object(self._request("GET", "/myself"))

    def search_issue_keys(self, jql: str, limit: int) -> list[str]:
        # Jira Cloud removed GET /search (CHANGE-2046); its replacement is /search/jql. Server and Data Center only
        # have /search.
        path = "/search/jql" if self._credentials.deployment == JIRA_DEPLOYMENT_CLOUD else "/search"
        result = self._request("GET", path, query={"jql": jql, "fields": "key", "maxResults": limit})
        issues = result.get("issues") if isinstance(result, dict) else None
        if not isinstance(issues, list):
            raise JiraResponseError("Unexpected search response")
        return [str(issue.get("key")) for issue in issues if isinstance(issue, dict) and issue.get("key")]

    def list_comments(self, key: str, start_at: int, max_results: int) -> dict[str, Any]:
        query = {"startAt": start_at, "maxResults": max_results}
        result = self._request("GET", f"{self._issue_path(key)}/comment", query=query)
        if not isinstance(result, dict):
            raise JiraResponseError("Unexpected comment list response")
        return result

    def add_comment(self, key: str, body: str) -> dict[str, Any]:
        return self._expect_object(self._json("POST", f"{self._issue_path(key)}/comment", {"body": body}))

    def create_issue(self, fields: dict[str, Any]) -> dict[str, Any]:
        return self._expect_object(self._json("POST", "/issue", {"fields": fields}))

    def update_issue(self, key: str, fields: dict[str, Any], update: dict[str, Any]) -> None:
        payload: dict[str, Any] = {}
        if fields:
            payload["fields"] = fields
        if update:
            payload["update"] = update
        self._json("PUT", self._issue_path(key), payload)

    def get_transitions(self, key: str) -> list[dict[str, Any]]:
        result = self._request("GET", f"{self._issue_path(key)}/transitions")
        transitions = result.get("transitions") if isinstance(result, dict) else None
        if not isinstance(transitions, list):
            raise JiraResponseError("Unexpected transitions response")
        return transitions

    def transition_issue(self, key: str, transition_id: str, fields: dict[str, Any]) -> None:
        payload: dict[str, Any] = {"transition": {"id": transition_id}}
        if fields:
            payload["fields"] = fields
        self._json("POST", f"{self._issue_path(key)}/transitions", payload)

    def download_attachment(self, attachment_id: str, max_bytes: int) -> bytes:
        """Fetch an attachment's bytes. Redirects are not followed, so a gateway that redirects raises HTTPError."""
        # Jira Cloud answers with a redirect unless asked not to; redirects are never followed here.
        query = {"redirect": "false"} if self._credentials.deployment == JIRA_DEPLOYMENT_CLOUD else None
        path = f"/attachment/content/{quote(attachment_id, safe='')}"
        return self._request("GET", path, query=query, raw_limit=max_bytes)

    def add_attachment(self, key: str, filename: str, data: bytes) -> list[dict[str, Any]]:
        boundary = "scribe-" + secrets.token_hex(16)
        result = self._request(
            "POST",
            f"{self._issue_path(key)}/attachments",
            body=build_multipart(filename, data, boundary),
            content_type=f"multipart/form-data; boundary={boundary}",
            extra_headers={"X-Atlassian-Token": "no-check"},
        )
        if not isinstance(result, list):
            raise JiraResponseError("Unexpected attachment response")
        return result

    @staticmethod
    def _expect_object(result: Any) -> dict[str, Any]:
        if not isinstance(result, dict):
            raise JiraResponseError("Unexpected response")
        return result
