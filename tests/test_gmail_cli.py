from __future__ import annotations

import contextlib
import io
import json
import unittest.mock

from google_fakes import FakeGmailService
from support import TempDirTestCase, profiles_payload

from scribe.cli import run
from scribe.ledger import Ledger

RULES = {
    "schema": "scribe.gmail-rules/v1",
    "rules": [{"name": "promos", "query": "from:news@example.org", "min_age_days": 30, "action": "archive"}],
}


class GmailCliTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.client = FakeGmailService({"m1": ({"INBOX"}, "example.org")}, lambda q: ["m1"])
        patcher = unittest.mock.patch("scribe.gmail_cleanup.client.default_transport", return_value=self.client)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.profiles = self.write_profiles(
            profiles_payload(synthetic={"gmail": {"protected_labels": ["Keep-Forever"]}})
        )
        self.rules = self.base / "rules.json"
        self.rules.write_text(json.dumps(RULES), encoding="utf-8")
        self.rules.chmod(0o600)
        self.credentials = self.base / "google.json"
        self.write_credentials(["https://www.googleapis.com/auth/gmail.modify"])

    def write_credentials(self, scopes: list[str]) -> None:
        self.credentials.write_text(
            json.dumps(
                {
                    "schema": "scribe.google-credentials/v1",
                    "client_id": "synthetic-client",
                    "client_secret": "synthetic-secret",
                    "refresh_token": "synthetic-refresh",
                    "scopes": scopes,
                }
            ),
            encoding="utf-8",
        )
        self.credentials.chmod(0o600)

    def invoke(self, *argv: str) -> tuple[int, dict]:
        out = io.StringIO()
        env = {"SCRIBE_STATE_DIR": str(self.base / "state"), "SCRIBE_CONFIG_DIR": str(self.base / "cfg")}
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = run(list(argv), environ=env)
        text = out.getvalue()
        return code, json.loads(text) if text else {}

    def base_args(self, command: str) -> list[str]:
        return ["gmail", command, "--profiles", str(self.profiles), "--credentials", str(self.credentials)]

    def test_cleanup_is_a_dry_run_and_apply_needs_the_reviewed_digest(self) -> None:
        args = [*self.base_args("cleanup"), "--rules", str(self.rules)]
        code, preview = self.invoke(*args)
        self.assertEqual((code, preview["mode"], preview["gmail"]["rules"][0]["matched"]), (0, "dry-run", 1))
        self.assertEqual(self.client.modifications, [])
        digest = preview["gmail"]["rules_digest"]

        code, _ = self.invoke(*args, "--apply")  # no digest: refused with an error exit, nothing changed
        self.assertEqual((code, self.client.modifications), (1, []))

        code, applied = self.invoke(*args, "--apply", "--rules-digest", digest)
        self.assertEqual(code, 0)
        self.assertEqual(self.client.labels["m1"], set())

        code, undone = self.invoke(*self.base_args("undo"), applied["batch_id"], "--apply")
        self.assertEqual((code, undone["counts"]), (0, {"applied": 1}))
        self.assertEqual(self.client.labels["m1"], {"INBOX"})
        self.assertEqual(len(Ledger(self.base / "state" / "actions.jsonl").read()), 2)

    def test_credentials_without_a_modify_scope_stop_before_any_request(self) -> None:
        self.write_credentials(["https://www.googleapis.com/auth/gmail.compose"])
        code, _ = self.invoke(*self.base_args("cleanup"), "--rules", str(self.rules))
        self.assertEqual((code, self.client.requests), (1, []))
