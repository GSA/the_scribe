from __future__ import annotations

import os
import stat
import subprocess

from support import TempDirTestCase

from scribe.constants import ACTION_SCHEMA
from scribe.errors import LedgerError
from scribe.ledger import Ledger


def _record(ledger: Ledger, **overrides):
    fields = {
        "actor": "synthetic-operator",
        "profile": "synthetic",
        "connector": "jira",
        "operation": "comment.create",
        "target_id": "DEMO-1",
        "status": "applied",
    }
    fields.update(overrides)
    return ledger.append(**fields)


class LedgerTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.path = self.base / "state" / "actions.jsonl"
        self.ledger = Ledger(self.path)

    def test_append_creates_private_jsonl_with_required_fields(self) -> None:
        record = _record(self.ledger, after={"comment_id": "10001"}, undo={"delete_comment": "10001"})
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.path.parent).st_mode), 0o700)
        self.assertEqual(self.ledger.read(), [record])
        self.assertEqual(record["schema"], ACTION_SCHEMA)
        for key in ("action_id", "timestamp", "actor", "connector", "target_id", "operation", "status", "undo"):
            self.assertIn(key, record)

    def test_records_are_appended_in_order_and_never_rewritten(self) -> None:
        first = _record(self.ledger, target_id="DEMO-1")
        second = _record(self.ledger, target_id="DEMO-2", status="dry-run")
        self.assertEqual([r["action_id"] for r in self.ledger.read()], [first["action_id"], second["action_id"]])
        self.assertEqual(self.path.read_text().count("\n"), 2)

    def test_content_and_secret_shaped_metadata_is_refused(self) -> None:
        for bad in (
            {"body": "text"},
            {"comment": {"Authorization": "x"}},
            {"api_token": "x"},
            {"api_key": "x"},
            {"accessToken": "x"},
            {"private_key": "x"},
            {"note": "x" * 1000},
            {"nested": {"a": {"b": {"c": {"d": {"e": 1}}}}}},
            {"obj": object()},
        ):
            with self.subTest(bad=bad), self.assertRaises(LedgerError):
                _record(self.ledger, after=bad)
        self.assertFalse(self.path.exists())

    def test_digest_and_size_of_content_are_allowed(self) -> None:
        _record(self.ledger, after={"body_sha256": "ab" * 32, "body_length": 12, "attachment_count": 2})
        _record(self.ledger, after={"apiKeyHash": "ab" * 32, "access_token_length": 40})

    def test_invalid_status_is_refused(self) -> None:
        with self.assertRaises(LedgerError):
            _record(self.ledger, status="maybe")

    def test_symlink_and_loose_permissions_are_refused(self) -> None:
        _record(self.ledger)
        os.chmod(self.path, 0o644)
        with self.assertRaises(LedgerError):
            _record(self.ledger)
        with self.assertRaises(LedgerError):
            self.ledger.read()
        os.chmod(self.path, 0o600)
        link_dir = self.base / "linked"
        os.symlink(self.path.parent, link_dir)
        with self.assertRaises(LedgerError):
            _record(Ledger(link_dir / "actions.jsonl"))

    def test_torn_final_line_is_refused_rather_than_extended(self) -> None:
        _record(self.ledger)
        with open(self.path, "ab") as handle:
            handle.write(b'{"schema":')
        with self.assertRaises(LedgerError):
            _record(self.ledger)

    def test_ledger_inside_an_unignored_git_working_tree_is_refused(self) -> None:
        repo = self.base / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", os.fspath(repo)], check=True)
        with self.assertRaises(LedgerError):
            _record(Ledger(repo / "state" / "actions.jsonl"))
        (repo / ".gitignore").write_text("state/\n", encoding="utf-8")
        _record(Ledger(repo / "state" / "actions.jsonl"))

    def test_git_check_applies_to_the_actual_ledger_file_and_symlinked_ancestors_are_refused(self) -> None:
        repo = self.base / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", os.fspath(repo)], check=True)
        (repo / ".gitignore").write_text("actions.jsonl\n", encoding="utf-8")
        with self.assertRaises(LedgerError):
            _record(Ledger(repo / "audit.jsonl"))
        _record(Ledger(repo / "actions.jsonl"))
        (self.base / "real" / "state").mkdir(parents=True)
        os.symlink(self.base / "real", self.base / "linked")
        with self.assertRaises(LedgerError):
            _record(Ledger(self.base / "linked" / "state" / "actions.jsonl"))
