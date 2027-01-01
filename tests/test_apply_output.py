"""--apply output carries the audited outcome metadata and the HTTP status of failures (all connectors)."""

from __future__ import annotations

import contextlib
import io
import json
from unittest import mock

from support import TempDirTestCase, profiles_payload
from test_jira_writer import FakeJira

from scribe.cli import run
from scribe.confluence.client import UpstreamStatus
from scribe.gate import ActionOutcome, PlannedAction, run_gate
from scribe.google_http import GoogleApiError
from scribe.jira_client import JiraHTTPError
from scribe.ledger import Ledger
from scribe.policy import Policy
from scribe.profiles import parse_profiles


class ApplyOutputTests(TempDirTestCase):
    def invoke_jira(self, *argv: str, fake: FakeJira) -> tuple[int, dict]:
        out = io.StringIO()
        env = {
            "SCRIBE_STATE_DIR": str(self.base / "state"),
            "SCRIBE_CONFIG_DIR": str(self.base / "cfg"),
            "SCRIBE_ACTOR": "synthetic-operator",
        }
        profiles = str(self.write_profiles())
        with contextlib.redirect_stdout(out), mock.patch("scribe.jira_cli.make_client", return_value=fake):
            code = run(["jira", "--profiles", profiles, *argv, "--apply"], environ=env)
        return code, json.loads(out.getvalue())

    def test_create_output_shows_the_new_issue_key(self) -> None:
        fake = FakeJira()
        code, report = self.invoke_jira("create", "--project", "DEMO", "--type", "Task", "--summary", "s", fake=fake)
        self.assertEqual(code, 0)
        key = report["actions"][0]["outcome"]["issue_key"]
        self.assertIn(key, fake.issues)

    def test_deduplicated_action_is_flagged_in_output(self) -> None:
        fake = FakeJira()
        args = ("create", "--project", "DEMO", "--type", "Task", "--summary", "s", "--idempotency-key", "k1")
        _, first = self.invoke_jira(*args, fake=fake)
        code, second = self.invoke_jira(*args, fake=fake)
        self.assertEqual(code, 0)
        self.assertNotIn("deduplicated", first["actions"][0]["outcome"])
        self.assertTrue(second["actions"][0]["outcome"]["deduplicated"])
        self.assertEqual(second["actions"][0]["outcome"]["issue_key"], first["actions"][0]["outcome"]["issue_key"])

    def test_forbidden_jira_call_shows_status_in_output(self) -> None:
        fake = FakeJira()

        def forbidden(*_a, **_k):
            raise JiraHTTPError(403)

        fake.create_issue = forbidden
        code, report = self.invoke_jira("create", "--project", "DEMO", "--type", "Task", "--summary", "s", fake=fake)
        self.assertEqual(code, 1)
        self.assertEqual(report["actions"][0]["reason"], "JiraHTTPError (HTTP 403)")

    def test_failure_status_for_every_connector_and_no_message_leak(self) -> None:
        policy = Policy(parse_profiles(profiles_payload()).select("synthetic"))
        ledger = Ledger(self.base / "state" / "actions.jsonl")
        errors = [
            UpstreamStatus(403),
            GoogleApiError(429, "rate-limited"),
            RuntimeError("upstream said: confidential text"),
        ]
        expected = ["UpstreamStatus (HTTP 403)", "GoogleApiError (HTTP 429)", "RuntimeError"]
        for exc, reason in zip(errors, expected, strict=True):

            def boom(_action: PlannedAction, exc: Exception = exc) -> ActionOutcome:
                raise exc

            action = PlannedAction("jira", "comment.create", "DEMO-1", {"n": 1})
            report = run_gate(
                [action], apply=True, policy=policy, ledger=ledger, executor=boom, actor="synthetic-operator"
            )
            result = report.to_dict()["actions"][0]
            self.assertEqual(result["reason"], reason)
            self.assertNotIn("confidential", json.dumps(report.to_dict()))
        self.assertEqual(ledger.read()[0]["error"], {"type": "UpstreamStatus"})

    def test_dry_run_and_unreported_metadata_show_no_outcome(self) -> None:
        policy = Policy(parse_profiles(profiles_payload()).select("synthetic"))
        ledger = Ledger(self.base / "state" / "actions.jsonl")
        action = PlannedAction("jira", "comment.create", "DEMO-1", {"n": 1})
        plan = run_gate([action], apply=False, policy=policy, ledger=ledger, executor=mock.Mock(), actor="a")
        self.assertIsNone(plan.to_dict()["actions"][0]["outcome"])
        bad = ActionOutcome(after={"body": "content-shaped key is rejected by the ledger"})
        applied = run_gate(
            [action], apply=True, policy=policy, ledger=ledger, executor=lambda _a: bad, actor="synthetic-operator"
        )
        self.assertIsNone(applied.to_dict()["actions"][0]["outcome"])
