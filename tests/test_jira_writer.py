from __future__ import annotations

import contextlib
import io
import json
import os
from typing import Any

from support import TempDirTestCase, profiles_payload

from scribe.cli import run
from scribe.gate import run_gate
from scribe.jira_client import (
    JiraAttachmentChangedError,
    JiraConnectionError,
    JiraHTTPError,
    JiraInputError,
    JiraTransitionError,
)
from scribe.jira_writer import (
    JiraExecutor,
    idempotency_label,
    load_extra_fields,
    plan_attach,
    plan_comment,
    plan_create,
    plan_transition,
    plan_update,
)
from scribe.ledger import Ledger
from scribe.policy import Policy
from scribe.profiles import parse_profiles


class FakeJira:
    """In-memory stand-in for the Jira client; records every mutation."""

    def __init__(self) -> None:
        self.comments: dict[str, list[dict[str, Any]]] = {}
        self.issues: dict[str, dict[str, Any]] = {"DEMO-1": {"status": "To Do", "attachment": [], "labels": []}}
        self.transitions = [
            {"id": "11", "name": "Start", "to": {"name": "In Progress"}},
            {"id": "21", "name": "Finish", "to": {"name": "Done"}},
        ]
        self.calls: list[tuple[str, Any]] = []
        self.counter = 100
        self.contents: dict[str, bytes] = {}

    def _next(self) -> int:
        self.counter += 1
        return self.counter

    def get_issue(self, key, fields):
        issue = self.issues[key]
        return {"fields": {"status": {"name": issue["status"]}, "attachment": issue["attachment"]}}

    def search_issue_keys(self, jql, limit):
        return [k for k, v in self.issues.items() if any(label in jql for label in v["labels"])][:limit]

    def list_comments(self, key, start_at, max_results):
        items = self.comments.get(key, [])
        return {"total": len(items), "comments": items[start_at : start_at + max_results]}

    def add_comment(self, key, body):
        self.calls.append(("add_comment", key))
        comment = {"id": str(self._next()), "body": body}
        self.comments.setdefault(key, []).append(comment)
        return comment

    def create_issue(self, fields):
        self.calls.append(("create_issue", fields["project"]["key"]))
        key = f"{fields['project']['key']}-{self._next()}"
        self.issues[key] = {"status": "To Do", "attachment": [], "labels": fields.get("labels", [])}
        return {"id": str(self._next()), "key": key}

    def update_issue(self, key, fields, update):
        self.calls.append(("update_issue", key))

    def get_transitions(self, key):
        return self.transitions

    def transition_issue(self, key, transition_id, fields):
        self.calls.append(("transition_issue", transition_id))
        target = next(t for t in self.transitions if t["id"] == transition_id)["to"]["name"]
        self.issues[key]["status"] = target

    def add_attachment(self, key, filename, data):
        self.calls.append(("add_attachment", filename))
        item = {"id": str(self._next()), "filename": filename, "size": len(data)}
        self.issues[key]["attachment"].append(item)
        self.contents[item["id"]] = data
        return [item]

    def download_attachment(self, attachment_id, max_bytes):
        self.calls.append(("download_attachment", attachment_id))
        if attachment_id not in self.contents:
            raise JiraConnectionError("unreachable")
        return self.contents[attachment_id]

    @property
    def mutations(self) -> list[tuple[str, Any]]:
        return self.calls


class JiraWriterTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.fake = FakeJira()
        self.policy = Policy(parse_profiles(profiles_payload()).select("synthetic"))
        self.ledger = Ledger(self.base / "state" / "actions.jsonl")

    def gate(self, actions, *, apply: bool):
        return run_gate(
            actions,
            apply=apply,
            policy=self.policy,
            ledger=self.ledger,
            executor=JiraExecutor(self.fake),
            actor="synthetic-operator",
        )

    # --- scope and dry-run
    def test_dry_run_previews_without_calling_jira_or_writing_the_ledger(self) -> None:
        report = self.gate([plan_comment("DEMO-1", "hello there")], apply=False)
        self.assertEqual(report.actions[0].status, "planned")
        self.assertEqual(report.actions[0].action.preview["body_length"], len("hello there"))
        self.assertEqual(self.fake.calls, [])
        self.assertFalse(self.ledger.path.exists())

    def test_out_of_scope_project_is_refused_before_any_call_for_every_operation(self) -> None:
        path = self.base / "f.txt"
        path.write_bytes(b"data")
        actions = [
            plan_comment("OTHER-1", "x"),
            plan_create("OTHER", "Task", "s"),
            plan_update("OTHER-1", summary="s"),
            plan_transition("OTHER-1", "Done"),
            plan_attach("OTHER-1", str(path)),
        ]
        for action in actions:
            report = self.gate([action], apply=True)
            self.assertTrue(report.refused, action.operation)
        self.assertEqual(self.fake.calls, [])
        self.assertFalse(self.ledger.path.exists())

    # --- comment
    def test_apply_comment_records_comment_id_and_no_body_text(self) -> None:
        report = self.gate([plan_comment("DEMO-1", "secret-ish words")], apply=True)
        self.assertTrue(report.ok)
        record = self.ledger.read()[0]
        self.assertEqual(record["after"]["comment_id"], self.fake.comments["DEMO-1"][0]["id"])
        self.assertNotIn("secret-ish", json.dumps(record))
        self.assertEqual(record["undo"]["delete_comment"]["issue"], "DEMO-1")

    def test_identical_comment_retry_does_not_double_post(self) -> None:
        self.gate([plan_comment("DEMO-1", "same text")], apply=True)
        report = self.gate([plan_comment("DEMO-1", "same text")], apply=True)
        self.assertTrue(report.ok)
        self.assertEqual(len(self.fake.comments["DEMO-1"]), 1)
        self.assertTrue(self.ledger.read()[-1]["after"]["deduplicated"])

    def test_allow_duplicate_posts_again(self) -> None:
        self.gate([plan_comment("DEMO-1", "same text")], apply=True)
        self.gate([plan_comment("DEMO-1", "same text", allow_duplicate=True)], apply=True)
        self.assertEqual(len(self.fake.comments["DEMO-1"]), 2)

    def test_idempotency_key_dedupes_even_when_the_text_changes(self) -> None:
        self.gate([plan_comment("DEMO-1", "first", idempotency_key="run-1")], apply=True)
        self.gate([plan_comment("DEMO-1", "reworded", idempotency_key="run-1")], apply=True)
        self.gate([plan_comment("DEMO-1", "other run", idempotency_key="run-2")], apply=True)
        self.assertEqual(len(self.fake.comments["DEMO-1"]), 2)

    def test_idempotency_key_is_matched_exactly_not_as_a_substring(self) -> None:
        self.gate([plan_comment("DEMO-1", "a", idempotency_key="run-10")], apply=True)
        self.gate([plan_comment("DEMO-1", "b", idempotency_key="run-1")], apply=True)
        self.assertEqual(len(self.fake.comments["DEMO-1"]), 2)

    def test_allow_duplicate_wins_over_an_idempotency_key(self) -> None:
        for _ in range(2):
            self.gate([plan_comment("DEMO-1", "a", idempotency_key="k", allow_duplicate=True)], apply=True)
        self.assertEqual(len(self.fake.comments["DEMO-1"]), 2)

    def test_comment_limit_includes_the_idempotency_marker(self) -> None:
        with self.assertRaises(JiraInputError):
            plan_comment("DEMO-1", "x" * 32767, idempotency_key="k")

    def test_empty_or_oversized_comment_is_rejected(self) -> None:
        with self.assertRaises(JiraInputError):
            plan_comment("DEMO-1", "   ")
        with self.assertRaises(JiraInputError):
            plan_comment("DEMO-1", "x" * 40000)
        with self.assertRaises(JiraInputError):
            plan_comment("not a key", "x")

    # --- create / update
    def test_create_records_issue_key_and_dedupes_by_idempotency_key(self) -> None:
        action = plan_create("DEMO", "Task", "Synthetic summary", idempotency_key="k1", labels=["a"])
        self.assertEqual(action.preview["idempotency_label"], idempotency_label("k1"))
        self.gate([action], apply=True)
        created = self.ledger.read()[0]["after"]["issue_key"]
        self.assertTrue(created.startswith("DEMO-"))
        self.gate([plan_create("DEMO", "Task", "Synthetic summary", idempotency_key="k1")], apply=True)
        self.assertEqual([c for c in self.fake.calls if c[0] == "create_issue"], [("create_issue", "DEMO")])

    def test_update_preview_names_fields_and_requires_a_change(self) -> None:
        action = plan_update("DEMO-1", summary="New", add_labels=["x"], extra_fields={"customfield_1": 3})
        self.assertEqual(action.preview["fields"], ["customfield_1", "labels", "summary"])
        with self.assertRaises(JiraInputError):
            plan_update("DEMO-1")
        self.gate([action], apply=True)
        self.assertIn(("update_issue", "DEMO-1"), self.fake.calls)

    def test_extra_fields_file_rejects_reserved_keys_and_symlinks(self) -> None:
        path = self.base / "fields.json"
        path.write_text(json.dumps({"project": {"key": "OTHER"}}), encoding="utf-8")
        with self.assertRaises(JiraInputError):
            load_extra_fields(str(path))
        link = self.base / "link.json"
        link.symlink_to(path)
        with self.assertRaises(JiraInputError):
            load_extra_fields(str(link))

    # --- transition
    def test_transition_by_name_and_noop_when_already_there(self) -> None:
        self.gate([plan_transition("DEMO-1", "In Progress")], apply=True)
        self.assertEqual(self.fake.issues["DEMO-1"]["status"], "In Progress")
        self.assertEqual(self.ledger.read()[0]["undo"], {"transition_back_to": "To Do"})
        self.fake.transitions = []
        report = self.gate([plan_transition("DEMO-1", "in progress")], apply=True)
        self.assertTrue(report.ok)
        self.assertTrue(self.ledger.read()[-1]["after"]["deduplicated"])

    def test_transition_is_a_noop_when_already_at_the_target_even_if_still_offered(self) -> None:
        self.gate([plan_transition("DEMO-1", "Start")], apply=True)
        self.gate([plan_transition("DEMO-1", "Start")], apply=True)
        self.assertEqual([c for c in self.fake.calls if c[0] == "transition_issue"], [("transition_issue", "11")])

    def test_previews_hold_summary_digests_not_text(self) -> None:
        for action in (plan_create("DEMO", "Task", "Private words"), plan_update("DEMO-1", summary="Private words")):
            self.assertNotIn("Private words", json.dumps(action.preview))
            self.assertEqual(action.preview["summary_length"], len("Private words"))

    def test_unavailable_or_ambiguous_transition_fails_and_is_audited(self) -> None:
        report = self.gate([plan_transition("DEMO-1", "Archive")], apply=True)
        self.assertEqual(report.actions[0].reason, JiraTransitionError.__name__)
        self.assertEqual(self.ledger.read()[0]["status"], "failed")
        self.fake.transitions.append({"id": "31", "name": "Finish", "to": {"name": "Closed"}})
        report = self.gate([plan_transition("DEMO-1", "Finish")], apply=True)
        self.assertEqual(report.actions[0].reason, JiraTransitionError.__name__)

    def test_planners_reject_reserved_extra_fields(self) -> None:
        reserved = {"project": {"key": "OTHER"}}
        for plan in (
            lambda: plan_create("DEMO", "Task", "s", extra_fields=reserved),
            lambda: plan_create("DEMO", "Task", "s", extra_fields={"issuetype": {"name": "Bug"}}),
            lambda: plan_update("DEMO-1", extra_fields={"labels": ["x"]}),
            lambda: plan_transition("DEMO-1", "Done", extra_fields={"summary": "x"}),
        ):
            with self.assertRaises(JiraInputError):
                plan()

    # --- attach
    def test_attach_previews_name_size_digest_and_records_attachment_id(self) -> None:
        path = self.base / "report.txt"
        path.write_bytes(b"synthetic bytes")
        action = plan_attach("DEMO-1", str(path))
        self.assertEqual((action.preview["filename"], action.preview["size_bytes"]), ("report.txt", 15))
        self.gate([action], apply=True)
        record = self.ledger.read()[0]
        self.assertEqual(record["after"]["attachment_id"], self.fake.issues["DEMO-1"]["attachment"][0]["id"])
        report = self.gate([plan_attach("DEMO-1", str(path))], apply=True)
        self.assertEqual(len(self.fake.issues["DEMO-1"]["attachment"]), 1)
        after = self.ledger.read()[-1]["after"]
        self.assertTrue(after["skipped"])
        self.assertEqual(after["skip_reason"], "identical_attachment_exists")
        self.assertEqual(report.actions[0].status, "applied")

    def test_attach_uploads_same_name_and_size_with_different_content(self) -> None:
        path = self.base / "report.txt"
        path.write_bytes(b"aaaa")
        self.gate([plan_attach("DEMO-1", str(path))], apply=True)
        path.write_bytes(b"bbbb")
        self.gate([plan_attach("DEMO-1", str(path))], apply=True)
        self.assertEqual(len(self.fake.issues["DEMO-1"]["attachment"]), 2)
        self.assertNotIn("skipped", self.ledger.read()[-1]["after"])

    def test_attach_uploads_when_the_existing_content_cannot_be_read(self) -> None:
        path = self.base / "report.txt"
        path.write_bytes(b"aaaa")
        self.gate([plan_attach("DEMO-1", str(path))], apply=True)
        self.fake.contents.clear()
        self.gate([plan_attach("DEMO-1", str(path))], apply=True)
        self.assertEqual(len(self.fake.issues["DEMO-1"]["attachment"]), 2)

    def test_attach_refuses_a_file_that_changed_after_the_preview(self) -> None:
        path = self.base / "report.txt"
        path.write_bytes(b"one")
        action = plan_attach("DEMO-1", str(path))
        path.write_bytes(b"two")
        report = self.gate([action], apply=True)
        self.assertEqual(report.actions[0].reason, JiraAttachmentChangedError.__name__)
        self.assertEqual(self.fake.calls, [])

    def test_attach_rejects_bad_names_empty_files_and_symlinks(self) -> None:
        path = self.base / "report.txt"
        path.write_bytes(b"x")
        for bad in ("../x", 'a"b', "a\nb", ".."):
            with self.assertRaises(JiraInputError):
                plan_attach("DEMO-1", str(path), name=bad)
        empty = self.base / "empty.txt"
        empty.write_bytes(b"")
        with self.assertRaises(JiraInputError):
            plan_attach("DEMO-1", str(empty))
        link = self.base / "link.txt"
        link.symlink_to(path)
        with self.assertRaises(JiraInputError):
            plan_attach("DEMO-1", str(link))

    def test_upstream_failure_is_audited_by_type_only(self) -> None:
        def boom(*_a, **_k):
            raise JiraHTTPError(500)

        self.fake.add_comment = boom
        report = self.gate([plan_comment("DEMO-1", "x")], apply=True)
        self.assertFalse(report.ok)
        self.assertEqual(self.ledger.read()[0]["error"], {"type": "JiraHTTPError"})


class JiraCliTests(TempDirTestCase):
    def invoke(self, *argv: str, env_extra: dict[str, str] | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        env = {
            "SCRIBE_STATE_DIR": str(self.base / "state"),
            "SCRIBE_CONFIG_DIR": str(self.base / "cfg"),
            "SCRIBE_ACTOR": "synthetic-operator",
            **(env_extra or {}),
        }
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = run(list(argv), environ=env)
        return code, out.getvalue(), err.getvalue()

    def test_dry_run_is_the_default_and_needs_no_credentials(self) -> None:
        profiles = str(self.write_profiles())
        code, out, _ = self.invoke("jira", "--profiles", profiles, "comment", "DEMO-1", "--body", "hello")
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertEqual((report["mode"], report["counts"]), ("dry-run", {"planned": 1}))
        self.assertFalse((self.base / "state").exists())

    def test_out_of_scope_exits_refused(self) -> None:
        profiles = str(self.write_profiles())
        code, out, _ = self.invoke("jira", "--profiles", profiles, "comment", "OTHER-1", "--body", "hello")
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(out)["counts"], {"refused": 1})

    def test_apply_without_credentials_fails_after_the_scope_check_without_a_ledger(self) -> None:
        profiles = str(self.write_profiles())
        code, _, err = self.invoke("jira", "--profiles", profiles, "comment", "DEMO-1", "--body", "hi", "--apply")
        self.assertEqual(code, 1)
        self.assertIn("does not exist", err)
        self.assertFalse((self.base / "state" / "actions.jsonl").exists())

    def test_out_of_scope_apply_is_refused_before_credentials_are_read(self) -> None:
        profiles = str(self.write_profiles())
        code, _, _ = self.invoke("jira", "--profiles", profiles, "comment", "OTHER-1", "--body", "x", "--apply")
        self.assertEqual(code, 3)

    def test_body_file_and_attach_dry_run(self) -> None:
        profiles = str(self.write_profiles())
        body = self.base / "body.txt"
        body.write_text("from a file", encoding="utf-8")
        code, out, _ = self.invoke("jira", "--profiles", profiles, "comment", "DEMO-1", "--body-file", str(body))
        self.assertEqual(json.loads(out)["actions"][0]["preview"]["body_length"], len("from a file"))
        code, out, _ = self.invoke("jira", "--profiles", profiles, "attach", "DEMO-1", str(body))
        self.assertEqual(json.loads(out)["actions"][0]["preview"]["filename"], "body.txt")
        self.assertEqual(code, 0)

    def test_apply_with_credentials_uses_the_client_and_audits(self) -> None:
        from unittest import mock

        profiles = str(self.write_profiles())
        fake = FakeJira()
        with mock.patch("scribe.jira_cli.make_client", return_value=fake):
            code, out, _ = self.invoke("jira", "--profiles", profiles, "comment", "DEMO-1", "--body", "hi", "--apply")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["counts"], {"applied": 1})
        self.assertEqual(len(fake.comments["DEMO-1"]), 1)
        mode = os.stat(self.base / "state" / "actions.jsonl").st_mode & 0o777
        self.assertEqual(mode, 0o600)
