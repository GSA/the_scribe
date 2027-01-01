from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from google_fakes import FakeTransport, json_response, token_response
from support import TempDirTestCase

from scribe.auth_status import auth_status

MODIFY = "https://www.googleapis.com/auth/gmail.modify"
SECRETS = ("synthetic-refresh", "synthetic-client-secret", "synthetic-jira-token", "synthetic-wiki-token")


class _Handler(BaseHTTPRequestHandler):
    status = 200

    def do_GET(self) -> None:  # noqa: N802
        body = {
            "/gw/rest/api/2/myself": {"emailAddress": "user@example.org", "name": "demo"},
            "/wiki/rest/api/user/current": {"displayName": "Demo User"},
        }.get(self.path, {})
        self.send_response(type(self).status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, *_args) -> None:
        pass


class AuthStatusTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        _Handler.status = 200
        self.server = HTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]
        self.cfg = self.base / "cfg"
        self.cfg.mkdir(mode=0o700)
        self.env = {"SCRIBE_CONFIG_DIR": str(self.cfg)}

    def put(self, name: str, payload: dict, mode: int = 0o600) -> None:
        path = self.cfg / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        path.chmod(mode)

    def put_all(self) -> None:
        self.put(
            "google-write.local.json",
            {
                "schema": "scribe.google-credentials/v1",
                "client_id": "synthetic-client.apps.example.org",
                "client_secret": "synthetic-client-secret",
                "refresh_token": "synthetic-refresh",
                "scopes": [MODIFY],
            },
        )
        self.put(
            "jira-credentials.local.json",
            {
                "schema": "scribe.jira-credentials/v1",
                "base_url": f"http://127.0.0.1:{self.port}/gw",
                "auth": {"type": "bearer", "token": "synthetic-jira-token"},
            },
        )
        self.put(
            "confluence.credentials.local.json",
            {
                "schema": "scribe.confluence-credentials/v1",
                "base_url": f"http://127.0.0.1:{self.port}/wiki",
                "token": "synthetic-wiki-token",
            },
        )

    def test_reports_account_and_scopes_and_never_secrets(self) -> None:
        self.put_all()
        transport = FakeTransport(
            token_response(scope=MODIFY), json_response(200, {"emailAddress": "user@example.org"})
        )
        results = {r["service"]: r for r in auth_status(self.env, transport=transport)}
        self.assertEqual({k: v["state"] for k, v in results.items()}, dict.fromkeys(results, "ok"))
        self.assertEqual(results["google"]["account"], "user@example.org")
        self.assertEqual(results["google"]["scopes"], [MODIFY])
        self.assertEqual(results["jira"]["account"], "user@example.org")
        self.assertEqual(results["confluence"]["account"], "Demo User")
        self.assertTrue(results["jira"]["path"].endswith("jira-credentials.local.json"))
        dumped = json.dumps(results)
        for secret in SECRETS:
            self.assertNotIn(secret, dumped)
        self.assertEqual([r.method for r in transport.api_requests()], ["GET"])

    def test_missing_invalid_and_rejected_credentials_are_distinguished(self) -> None:
        results = {r["service"]: r["state"] for r in auth_status(self.env, transport=FakeTransport())}
        self.assertEqual(set(results.values()), {"missing"})
        self.put_all()
        (self.cfg / "jira-credentials.local.json").chmod(0o644)
        _Handler.status = 401
        transport = FakeTransport(token_response(), json_response(401, {}))
        results = {r["service"]: r for r in auth_status(self.env, transport=transport)}
        self.assertEqual(results["jira"]["state"], "invalid")
        self.assertEqual(results["confluence"]["state"], "failed")
        self.assertEqual(results["google"]["state"], "failed")
        self.assertNotIn("synthetic", json.dumps(results))
