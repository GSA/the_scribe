from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import unittest.mock

from google_fakes import FakeTransport, json_response, token_response
from support import TempDirTestCase

from scribe.cli import run

COMPOSE = "https://www.googleapis.com/auth/gmail.compose"
TOKEN_ENV = "SCRIBE_GOOGLE_CREDENTIALS"


class EmailCommandTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.profiles = self.write_profiles()
        self.creds = self.base / "google-write.local.json"
        self.creds.write_text(
            json.dumps(
                {
                    "schema": "scribe.google-credentials/v1",
                    "client_id": "synthetic-client",
                    "client_secret": "synthetic-secret",
                    "refresh_token": "synthetic-refresh",
                    "scopes": [COMPOSE],
                }
            ),
            encoding="utf-8",
        )
        os.chmod(self.creds, 0o600)
        self.body_file = self.base / "body.txt"
        self.body_file.write_text("Synthetic body line.\n", encoding="utf-8")
        os.chmod(self.body_file, 0o600)
        self.transport = FakeTransport()

    def invoke(self, *argv: str) -> tuple[int, dict | None, str]:
        out, err = io.StringIO(), io.StringIO()
        env = {
            "SCRIBE_STATE_DIR": str(self.base / "state"),
            "SCRIBE_CONFIG_DIR": str(self.base / "cfg"),
            TOKEN_ENV: str(self.creds),
        }
        base = ["email", argv[0], "--profiles", str(self.profiles), "--profile", "synthetic", *argv[1:]]
        with (
            unittest.mock.patch("scribe.email_command.default_transport", return_value=self.transport),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = run(base, environ=env)
        text = out.getvalue()
        return code, (json.loads(text) if text.strip() else None), err.getvalue()

    def args(self, *extra: str, to: str = "a@example.org", subject: str = "Synthetic subject") -> list[str]:
        return ["--to", to, "--subject", subject, "--body-file", str(self.body_file), *extra]

    def ledger(self) -> list[dict]:
        path = self.base / "state" / "actions.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    # -- draft ----------------------------------------------------------------------------------------------

    def test_draft_defaults_to_dry_run_with_no_network_and_no_ledger(self) -> None:
        code, report, _ = self.invoke("draft", *self.args())
        self.assertEqual(code, 0)
        self.assertEqual(report["mode"], "dry-run")
        action = report["actions"][0]
        self.assertEqual((action["operation"], action["status"]), ("draft.create", "planned"))
        self.assertEqual(action["preview"]["recipient_domains"], [{"domain": "example.org", "count": 1}])
        self.assertNotIn("Synthetic body", json.dumps(report))
        self.assertNotIn("Synthetic subject", json.dumps(report))
        self.assertEqual(self.transport.requests, [])
        self.assertEqual(self.ledger(), [])

    def test_draft_apply_creates_a_draft_and_audits_ids_and_counts_only(self) -> None:
        self.transport.queue = [
            token_response(),
            json_response(200, {"id": "r1", "message": {"id": "m1", "threadId": "t1"}}),
        ]
        code, report, _ = self.invoke("draft", *self.args("--cc", "b@example.net"), "--apply")
        self.assertEqual(code, 0)
        self.assertEqual(report["actions"][0]["status"], "applied")
        request = self.transport.api_requests()[0]
        self.assertTrue(request.url.endswith("/drafts"))
        raw = json.loads(request.body)["message"]["raw"]
        mime = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode()
        self.assertIn("Synthetic body line.", mime)
        self.assertIn("b@example.net", mime)
        (record,) = self.ledger()
        self.assertEqual(
            (record["connector"], record["operation"], record["status"]), ("email", "draft.create", "applied")
        )
        self.assertEqual(record["after"]["draft_id"], "r1")
        self.assertEqual(
            record["after"]["recipient_domains"],
            [{"domain": "example.net", "count": 1}, {"domain": "example.org", "count": 1}],
        )
        self.assertEqual(record["undo"], {"delete_draft": "r1"})
        serialized = json.dumps(record)
        self.assertNotIn("Synthetic body", serialized)
        self.assertNotIn("Synthetic subject", serialized)
        self.assertNotIn("a@example.org", serialized)

    def test_unlisted_recipient_domain_is_refused_before_any_network_call(self) -> None:
        for command in ("draft", "send"):
            code, report, _ = self.invoke(command, *self.args("--apply", to="a@other.example.com"))
            self.assertEqual(code, 3, command)
            self.assertFalse(report["ok"])
        self.assertEqual(self.transport.requests, [])
        self.assertEqual(self.ledger(), [])

    def test_bcc_recipients_are_policy_checked_too(self) -> None:
        code, _, _ = self.invoke("draft", *self.args("--bcc", "x@other.example.com", "--apply"))
        self.assertEqual(code, 3)
        self.assertEqual(self.transport.requests, [])

    def test_cui_marked_draft_is_allowed_but_flagged(self) -> None:
        code, report, _ = self.invoke("draft", *self.args(subject="CUI//SP-PRVCY weekly"))
        self.assertEqual(code, 0)
        self.assertTrue(report["actions"][0]["preview"]["cui_marked"])

    # -- send -----------------------------------------------------------------------------------------------

    def test_send_defaults_to_dry_run(self) -> None:
        code, report, _ = self.invoke("send", *self.args())
        self.assertEqual((code, report["mode"], report["actions"][0]["status"]), (0, "dry-run", "planned"))
        self.assertEqual(self.transport.requests, [])

    def test_send_apply_sends_once_and_audits(self) -> None:
        self.creds.write_text(self.creds.read_text().replace(COMPOSE, "https://www.googleapis.com/auth/gmail.send"))
        self.transport.queue = [token_response(), json_response(200, {"id": "m9", "threadId": "t9"})]
        code, report, _ = self.invoke("send", *self.args("--apply"))
        self.assertEqual(code, 0)
        self.assertTrue(self.transport.api_requests()[0].url.endswith("/messages/send"))
        (record,) = self.ledger()
        self.assertEqual((record["operation"], record["status"]), ("message.send", "applied"))
        self.assertEqual(record["after"]["message_id"], "m9")
        self.assertIsNone(record["undo"])

    def test_cui_marked_send_is_refused_even_to_allowlisted_recipients(self) -> None:
        for kwargs in ({"subject": "CUI weekly"}, {}):
            if not kwargs:
                self.body_file.write_text("(CUI) paragraph one\n", encoding="utf-8")
            code, report, _ = self.invoke("send", *self.args("--apply", **kwargs))
            self.assertEqual(code, 3)
            self.assertIn("CUI", report["actions"][0]["reason"])
        self.assertEqual(self.transport.requests, [])
        self.assertEqual(self.ledger(), [])

    def test_cui_marked_send_to_outside_domain_is_refused_under_wildcard(self) -> None:
        self.profiles = self.write_profiles(
            {"schema": "scribe.profiles/v1", "profiles": {"synthetic": {"email": {"allow_recipient_domains": ["*"]}}}}
        )
        code, _, _ = self.invoke("send", *self.args(to="a@outside.example"))
        self.assertEqual(code, 0)
        code, report, _ = self.invoke("send", *self.args("--apply", to="a@outside.example", subject="CUI weekly"))
        self.assertEqual(code, 3)
        self.assertIn("CUI", report["actions"][0]["reason"])
        self.assertEqual(self.transport.requests, [])

    def _cui_profile(self, cui_domains: list[str], allow: list[str] | None = None) -> None:
        payload = json.loads(self.profiles.read_text())
        email_section = payload["profiles"]["synthetic"]["email"]
        email_section["allow_recipient_domains"] = allow or ["example.org", "example.net", "content.example.org"]
        email_section["allow_cui_recipient_domains"] = cui_domains
        self.profiles.write_text(json.dumps(payload), encoding="utf-8")
        self.creds.write_text(self.creds.read_text().replace(COMPOSE, "https://www.googleapis.com/auth/gmail.send"))

    def test_cui_send_is_allowed_when_every_recipient_is_at_a_cui_domain(self) -> None:
        self._cui_profile(["example.org"])
        self.transport.queue = [token_response(), json_response(200, {"id": "m1", "threadId": "t1"})]
        args = self.args("--cc", "b@example.org", "--bcc", "c@example.org", "--apply", subject="CUI//SP-PRVCY")
        code, _, _ = self.invoke("send", *args)
        self.assertEqual(code, 0)
        (record,) = self.ledger()
        self.assertEqual(record["status"], "applied")

    def test_cui_send_with_one_external_or_bcc_recipient_is_refused(self) -> None:
        self._cui_profile(["example.org"])
        for flag in ("--to", "--cc", "--bcc"):
            code, report, _ = self.invoke("send", *self.args("--apply", flag, "x@example.net", subject="CUI//SP-PRVCY"))
            self.assertEqual(code, 3, flag)
            self.assertIn("CUI", report["actions"][0]["reason"])
        self.assertEqual(self.transport.requests, [])
        self.assertEqual(self.ledger(), [])

    def test_controlled_banner_send_is_refused_without_a_cui_domain_setting(self) -> None:
        code, _, _ = self.invoke("send", *self.args("--apply", subject="CONTROLLED//SP-PRVCY"))
        self.assertEqual(code, 3)
        self.assertEqual(self.transport.requests, [])

    def test_wildcard_allowlist_does_not_make_outside_domains_cui_domains(self) -> None:
        self._cui_profile(["example.org"], allow=["*"])
        code, report, _ = self.invoke("send", *self.args("--apply", to="a@outside.example", subject="CUI weekly"))
        self.assertEqual(code, 3)
        self.assertIn("CUI", report["actions"][0]["reason"])
        self.assertEqual(self.transport.requests, [])
        self.assertEqual(self.ledger(), [])

    def test_cui_domains_are_exact_match_not_subdomains(self) -> None:
        self._cui_profile(["example.org"])
        code, _, _ = self.invoke("send", *self.args("--apply", to="a@content.example.org", subject="CUI weekly"))
        self.assertEqual(code, 3)
        self.assertEqual(self.transport.requests, [])

    def test_content_subdomain_recipient_is_accepted_and_audited(self) -> None:
        self._cui_profile(["content.example.org"])
        self.transport.queue = [token_response(), json_response(200, {"id": "m2", "threadId": "t2"})]
        code, _, _ = self.invoke("send", *self.args("--apply", to="a@content.example.org"))
        self.assertEqual(code, 0)
        (record,) = self.ledger()
        self.assertEqual(record["after"]["recipient_domains"], [{"domain": "content.example.org", "count": 1}])

    def test_failed_send_is_audited_by_type_and_not_retried(self) -> None:
        self.creds.write_text(self.creds.read_text().replace(COMPOSE, "https://www.googleapis.com/auth/gmail.send"))
        self.transport.queue = [token_response(), json_response(503, {"error": {"message": "synthetic upstream text"}})]
        code, _, _ = self.invoke("send", *self.args("--apply"))
        self.assertEqual(code, 1)
        self.assertEqual(len(self.transport.api_requests()), 1)
        (record,) = self.ledger()
        self.assertEqual((record["status"], record["error"]), ("failed", {"type": "GoogleApiError"}))

    def test_policy_refusal_wins_over_missing_credentials(self) -> None:
        self.creds.unlink()
        code, _, _ = self.invoke("send", *self.args("--apply", to="a@other.example.com"))
        self.assertEqual(code, 3)

    def test_missing_credentials_fail_only_when_applying(self) -> None:
        self.creds.unlink()
        code, _, _ = self.invoke("draft", *self.args())
        self.assertEqual(code, 0)
        code, _, err = self.invoke("draft", *self.args("--apply"))
        self.assertEqual(code, 1)
        self.assertIn("does not exist", err)
        self.assertEqual(self.ledger(), [])

    def test_body_from_stdin_and_size_limit(self) -> None:
        with unittest.mock.patch("sys.stdin", io.StringIO("stdin body\n")):
            code, _, _ = self.invoke("draft", "--to", "a@example.org", "--subject", "s", "--body-file", "-")
        self.assertEqual(code, 0)
        self.body_file.write_text("x" * (1024 * 1024 + 1), encoding="utf-8")
        code, _, err = self.invoke("draft", *self.args())
        self.assertEqual(code, 1)
        self.assertIn("body", err.lower())


if __name__ == "__main__":
    unittest.main()
