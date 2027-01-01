from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from support import TempDirTestCase

from scribe.errors import ConfigError
from scribe.jira_client import JiraClient, JiraConnectionError, JiraHTTPError, JiraResponseError
from scribe.jira_credentials import load_jira_credentials, parse_jira_credentials


def _payload(**overrides):
    base = {
        "schema": "scribe.jira-credentials/v1",
        "base_url": "https://jira.example.org/gateway",
        "auth": {"type": "bearer", "token": "synthetic-token"},
    }
    return {**base, **overrides}


class CredentialTests(TempDirTestCase):
    def test_parse_accepts_bearer_basic_and_gateway_headers(self) -> None:
        creds = parse_jira_credentials(_payload(headers={"x-api-key": "k"}))
        self.assertEqual((creds.base_url, creds.api_prefix), ("https://jira.example.org/gateway", "/rest/api/2"))
        self.assertEqual(creds.auth_header, "Bearer synthetic-token")
        basic = parse_jira_credentials(_payload(auth={"type": "basic", "username": "u", "password": "p"}))
        self.assertTrue(basic.auth_header.startswith("Basic "))
        self.assertNotIn("synthetic-token", repr(creds))

    def test_parse_rejects_unsafe_values(self) -> None:
        for bad in (
            _payload(base_url="http://jira.example.org"),
            _payload(base_url="https://user:pw@jira.example.org"),
            _payload(api_prefix="/rest/../x"),
            _payload(headers={"Authorization": "x"}),
            _payload(auth={"type": "bearer", "token": "a\nb"}),
            _payload(extra=1),
        ):
            with self.assertRaises(ConfigError):
                parse_jira_credentials(bad)

    def test_file_must_be_owner_only(self) -> None:
        path = self.base / "creds.json"
        path.write_text(json.dumps(_payload()), encoding="utf-8")
        path.chmod(0o644)
        with self.assertRaises(ConfigError):
            load_jira_credentials(path)
        path.chmod(0o600)
        self.assertEqual(load_jira_credentials(path).auth_header, "Bearer synthetic-token")


class _Handler(BaseHTTPRequestHandler):
    seen: list[dict] = []
    status = 200

    def _handle(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        type(self).seen.append(
            {
                "method": self.command,
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": body,
            }
        )
        if "/redirect" in self.path:
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/elsewhere")
            self.end_headers()
            return
        self.send_response(type(self).status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        if type(self).status != 200:
            self.wfile.write(b'{"secret": "leak"}')
        elif self.path.endswith("/attachments"):
            self.wfile.write(b'[{"id": "9", "filename": "a.txt"}]')
        else:
            self.wfile.write(b'{"id": "7", "key": "DEMO-7"}')

    do_GET = do_POST = do_PUT = _handle

    def log_message(self, *_args) -> None:
        pass


class ClientTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        _Handler.seen = []
        _Handler.status = 200
        self.server = HTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        port = self.server.server_address[1]
        creds = parse_jira_credentials(
            _payload(base_url=f"http://127.0.0.1:{port}/gw", headers={"x-api-key": "synthetic-key"})
        )
        self.client = JiraClient(creds)

    def test_create_posts_json_with_credentials_headers_and_gateway_prefix(self) -> None:
        result = self.client.create_issue({"summary": "s"})
        self.assertEqual(result["key"], "DEMO-7")
        seen = _Handler.seen[0]
        self.assertEqual((seen["method"], seen["path"]), ("POST", "/gw/rest/api/2/issue"))
        self.assertEqual(seen["headers"]["authorization"], "Bearer synthetic-token")
        self.assertEqual(seen["headers"]["x-api-key"], "synthetic-key")
        self.assertEqual(json.loads(seen["body"]), {"fields": {"summary": "s"}})

    def test_attachment_upload_is_multipart_with_the_xsrf_header(self) -> None:
        result = self.client.add_attachment("DEMO-1", "a.txt", b"payload")
        self.assertEqual(result[0]["id"], "9")
        seen = _Handler.seen[0]
        self.assertEqual(seen["headers"]["x-atlassian-token"], "no-check")
        self.assertIn(b'filename="a.txt"', seen["body"])
        self.assertIn(b"payload", seen["body"])

    def test_search_uses_the_endpoint_for_the_deployment(self) -> None:
        port = self.server.server_address[1]
        for deployment, path in (("server", "/search?"), ("cloud", "/search/jql?")):
            creds = parse_jira_credentials(_payload(base_url=f"http://127.0.0.1:{port}/gw", deployment=deployment))
            _Handler.seen = []
            with self.assertRaises(JiraResponseError):  # the fake replies without an issues list
                JiraClient(creds).search_issue_keys("project = DEMO", 1)
            self.assertTrue(_Handler.seen[0]["path"].startswith(f"/gw/rest/api/2{path}"), _Handler.seen[0]["path"])

    def test_cloud_attachment_download_asks_for_bytes_not_a_redirect(self) -> None:
        port = self.server.server_address[1]
        creds = parse_jira_credentials(_payload(base_url=f"http://127.0.0.1:{port}/gw", deployment="cloud"))
        JiraClient(creds).download_attachment("9", 1000)
        self.assertEqual(_Handler.seen[0]["path"], "/gw/rest/api/2/attachment/content/9?redirect=false")

    def test_bad_deployment_is_rejected(self) -> None:
        with self.assertRaises(ConfigError):
            parse_jira_credentials(_payload(deployment="mainframe"))

    def test_download_attachment_returns_raw_bytes_capped(self) -> None:
        self.assertEqual(self.client.download_attachment("9", 1000), b'{"id": "7", "key": "DEMO-7"}')
        self.assertEqual(_Handler.seen[0]["path"], "/gw/rest/api/2/attachment/content/9")
        with self.assertRaises(JiraResponseError):
            self.client.download_attachment("9", 5)

    def test_http_errors_carry_status_only_and_redirects_are_not_followed(self) -> None:
        _Handler.status = 403
        with self.assertRaises(JiraHTTPError) as caught:
            self.client.create_issue({})
        self.assertNotIn("leak", str(caught.exception))
        with self.assertRaises(JiraHTTPError) as caught:
            self.client._request("GET", "/redirect")
        self.assertEqual(caught.exception.status, 302)
        self.assertEqual(len(_Handler.seen), 2)

    def test_connection_failure_is_a_jira_error(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        with self.assertRaises(JiraConnectionError):
            self.client.get_transitions("DEMO-1")
