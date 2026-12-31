from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import unittest.mock

from support import TempDirTestCase, profiles_payload

from scribe.cli import add_gate_arguments, mode_from_args, run
from scribe.ledger import Ledger


class CliTests(TempDirTestCase):
    def invoke(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        env = {"SCRIBE_STATE_DIR": str(self.base / "state"), "SCRIBE_CONFIG_DIR": str(self.base / "cfg")}
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = run(list(argv), environ=env)
        return code, out.getvalue(), err.getvalue()

    def test_gate_arguments_default_to_dry_run_and_apply_is_explicit(self) -> None:
        parser = argparse.ArgumentParser()
        add_gate_arguments(parser)
        self.assertEqual(mode_from_args(parser.parse_args([])), "dry-run")
        self.assertEqual(mode_from_args(parser.parse_args(["--dry-run"])), "dry-run")
        self.assertEqual(mode_from_args(parser.parse_args(["--apply"])), "apply")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(["--apply", "--dry-run"])

    def test_profiles_validate_reports_profiles_without_echoing_allowlists(self) -> None:
        path = self.write_profiles()
        code, out, _ = self.invoke("profiles", "validate", "--profiles", str(path))
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["profiles"], ["synthetic"])

    def test_invalid_profiles_exit_nonzero(self) -> None:
        path = self.write_profiles(mode=0o644)
        code, _, err = self.invoke("profiles", "validate", "--profiles", str(path))
        self.assertEqual(code, 1)
        self.assertIn("0600", err)

    def test_check_allows_and_refuses_targets(self) -> None:
        path = self.write_profiles()
        base = ("check", "--profiles", str(path), "--profile", "synthetic")
        code, out, _ = self.invoke(*base, "jira", "DEMO-1")
        self.assertEqual((code, json.loads(out)["allowed"]), (0, True))
        code, out, _ = self.invoke(*base, "jira", "OTHER-1")
        self.assertEqual((code, json.loads(out)["allowed"]), (3, False))
        code, out, _ = self.invoke(*base, "email", "a@example.org", "b@example.net")
        self.assertEqual(code, 0)
        code, _, _ = self.invoke(*base, "gmail", "keep-forever")
        self.assertEqual(code, 3)

    def test_ledger_show_lists_records_newest_last(self) -> None:
        ledger = Ledger(self.base / "state" / "actions.jsonl")
        for target in ("DEMO-1", "DEMO-2"):
            ledger.append(actor="a", profile="p", connector="jira", operation="x", target_id=target, status="applied")
        code, out, _ = self.invoke("ledger", "show", "--limit", "1")
        self.assertEqual(code, 0)
        self.assertEqual([r["target_id"] for r in json.loads(out)["records"]], ["DEMO-2"])

    def test_scribe_profile_environment_selects_the_profile_for_the_installed_entry_point(self) -> None:
        payload = profiles_payload(
            first={"jira": {"allow_projects": ["DEMO"]}}, second={"jira": {"allow_projects": ["SAMPLE"]}}
        )
        path = self.write_profiles(payload)
        with unittest.mock.patch.dict(os.environ, {"SCRIBE_PROFILE": "second"}):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(run(["check", "--profiles", str(path), "jira", "SAMPLE-1"]), 0)
                self.assertEqual(run(["check", "--profiles", str(path), "jira", "DEMO-1"]), 3)
