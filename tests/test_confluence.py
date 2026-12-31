from __future__ import annotations

import contextlib
import io
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from fake_confluence import FakeConfluence
from support import TempDirTestCase, profiles_payload

from scribe import cli
from scribe.confluence import cli as confluence_cli
from scribe.confluence.client import ConfluenceClient, HttpTransport
from scribe.confluence.credentials import load_credentials, parse_credentials
from scribe.confluence.errors import ConfluenceError, VersionConflict
from scribe.confluence.writer import ConfluenceWriter
from scribe.errors import ConfigError, PolicyRefusal
from scribe.gate import run_gate
from scribe.ledger import Ledger
from scribe.policy import Policy
from scribe.profiles import parse_profiles

OLD = "<p>old</p><p>keep</p>"


class WriterTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.fake = FakeConfluence()
        self.fake.add_page("100", "DOCS", "Home", OLD, version=3)
        self.fake.add_page("200", "SECRET", "Other", "<p>x</p>", version=1)
        self.policy = Policy(parse_profiles(profiles_payload()).select("synthetic"))
        self.writer = ConfluenceWriter(ConfluenceClient(self.fake), self.policy)
        self.ledger = Ledger(self.base / "state" / "actions.jsonl")

    def gate(self, action, apply: bool):
        return run_gate(
            [action], apply=apply, policy=self.policy, ledger=self.ledger, executor=self.writer.execute, actor="demo"
        )

    def test_dry_run_update_shows_diff_and_versions_and_writes_nothing(self) -> None:
        action = self.writer.plan_update("DOCS", "100", "new text", "markdown", expected_version=3)
        report = self.gate(action, apply=False).to_dict()
        preview = report["actions"][0]["preview"]
        self.assertEqual((preview["previous_version"], preview["new_version"]), (3, 4))
        self.assertTrue(any(line.startswith("-<p>old</p>") for line in preview["diff"]))
        self.assertTrue(any(line.startswith("+<p>new text</p>") for line in preview["diff"]))
        self.assertEqual(self.fake.writes, [])
        self.assertFalse(self.ledger.path.exists())

    def test_apply_update_bumps_version_and_audits_page_and_versions(self) -> None:
        action = self.writer.plan_update("DOCS", "100", "new text", "markdown")
        self.assertTrue(self.gate(action, apply=True).ok)
        self.assertEqual(self.fake.pages["100"]["version"]["number"], 4)
        record = self.ledger.read()[0]
        self.assertEqual(
            (record["connector"], record["operation"], record["target_id"]), ("confluence", "page.update", "100")
        )
        self.assertEqual(record["before"]["version"], 3)
        self.assertEqual((record["after"]["previous_version"], record["after"]["version"]), (3, 4))
        self.assertNotIn("new text", json.dumps(record))

    def test_expected_version_mismatch_refuses_before_any_write(self) -> None:
        with self.assertRaises(VersionConflict):
            self.writer.plan_update("DOCS", "100", "new", "markdown", expected_version=2)
        self.assertEqual(self.fake.writes, [])

    def test_page_edited_between_plan_and_apply_is_not_overwritten(self) -> None:
        action = self.writer.plan_update("DOCS", "100", "mine", "markdown")
        self.fake.external_edit("100", "<p>theirs</p>")
        report = self.gate(action, apply=True)
        self.assertEqual(report.actions[0].status, "failed")
        self.assertEqual(report.actions[0].reason, "VersionConflict")
        self.assertEqual(self.fake.pages["100"]["body"]["storage"]["value"], "<p>theirs</p>")
        self.assertEqual(self.fake.writes, [])
        self.assertEqual(self.ledger.read()[0]["status"], "failed")

    def test_server_side_conflict_is_reported_as_a_version_conflict(self) -> None:
        action = self.writer.plan_update("DOCS", "100", "mine", "markdown")
        self.fake.force_conflict = True
        self.assertEqual(self.gate(action, apply=True).actions[0].reason, "VersionConflict")

    def test_update_checks_the_pages_real_space_not_just_the_requested_one(self) -> None:
        with self.assertRaises(PolicyRefusal):  # page 200 lives in a space that is not allowlisted
            self.writer.plan_update("DOCS", "200", "x", "markdown")
        with self.assertRaises(PolicyRefusal):  # even when the caller names the page's real (disallowed) space
            self.writer.plan_update("SECRET", "200", "x", "markdown")
        self.assertEqual(self.fake.writes, [])

    def test_out_of_scope_space_makes_no_network_call(self) -> None:
        for call in (
            lambda: self.writer.plan_create("SECRET", "T", "x", "markdown"),
            lambda: self.writer.plan_attach("SECRET", "100", "a.txt", b"x"),
        ):
            with self.assertRaises(PolicyRefusal):
                call()
        self.assertEqual(self.fake.calls, [])

    def test_unchanged_update_is_a_noop_plan(self) -> None:
        self.assertIsNone(self.writer.plan_update("DOCS", "100", OLD, "storage"))

    def test_create_applies_with_undo_handle_and_rejects_duplicate_title(self) -> None:
        action = self.writer.plan_create("DOCS", "New page", "# Hi", "markdown", parent_id="100")
        self.assertTrue(self.gate(action, apply=True).ok)
        record = self.ledger.read()[0]
        self.assertEqual(record["after"]["version"], 1)
        self.assertEqual(record["undo"], {"trash_page_id": record["after"]["page_id"]})
        with self.assertRaises(ConfluenceError):
            self.writer.plan_create("DOCS", "New page", "again", "markdown")

    def test_create_refuses_a_parent_in_another_space(self) -> None:
        with self.assertRaises(PolicyRefusal):
            self.writer.plan_create("DOCS", "T", "x", "markdown", parent_id="200")

    def test_attach_creates_then_versions_and_audits_digests_only(self) -> None:
        first = self.gate(self.writer.plan_attach("DOCS", "100", "report.txt", b"v1"), apply=True)
        second = self.gate(self.writer.plan_attach("DOCS", "100", "report.txt", b"v2 bytes"), apply=True)
        self.assertTrue(first.ok and second.ok)
        records = self.ledger.read()
        self.assertEqual([r["after"]["version"] for r in records], [1, 2])
        self.assertEqual(records[1]["undo"]["restore_version"], 1)
        self.assertNotIn("v2 bytes", json.dumps(records))

    def test_attach_rejects_unsafe_names_and_empty_files(self) -> None:
        for name in ("../x", "a/b", ".."):
            with self.assertRaises(ConfluenceError):
                self.writer.plan_attach("DOCS", "100", name, b"x")
        with self.assertRaises(ConfluenceError):
            self.writer.plan_attach("DOCS", "100", "a.txt", b"")


class CredentialTests(TempDirTestCase):
    def payload(self, **over):
        return {
            "schema": "scribe.confluence-credentials/v1",
            "base_url": "https://wiki.example.org/wiki",
            "token": "t",
            **over,
        }

    def test_valid_credentials_and_repr_hides_token(self) -> None:
        creds = parse_credentials(self.payload(username="demo@example.org"))
        self.assertNotIn("t'", repr(creds).replace("token", ""))
        self.assertNotIn("token=", repr(creds))

    def test_rejects_plain_http_non_loopback_and_embedded_credentials(self) -> None:
        for url in (
            "http://wiki.example.org",
            "https://u:p@wiki.example.org",
            "https://wiki.example.org/?a=1",
            "ftp://x",
        ):
            with self.assertRaises(ConfigError, msg=url):
                parse_credentials(self.payload(base_url=url))
        parse_credentials(self.payload(base_url="http://127.0.0.1:9"))

    def test_file_must_be_owner_only(self) -> None:
        path = self.base / "c.json"
        path.write_text(json.dumps(self.payload()))
        os.chmod(path, 0o644)
        with self.assertRaises(ConfigError):
            load_credentials(path)
        os.chmod(path, 0o600)
        self.assertEqual(load_credentials(path).token, "t")


class _Handler(BaseHTTPRequestHandler):
    seen: list = []

    def do_GET(self):  # noqa: N802
        _Handler.seen.append((self.path, self.headers.get("Authorization")))
        if self.path.startswith("/redir"):
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/x")
            self.end_headers()
            return
        body = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class HttpTransportTests(unittest.TestCase):
    def test_sends_credentials_and_never_follows_redirects(self) -> None:
        server = HTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        creds = parse_credentials(
            {
                "schema": "scribe.confluence-credentials/v1",
                "base_url": f"http://127.0.0.1:{server.server_port}",
                "token": "tok",
            }
        )
        transport = HttpTransport(creds, timeout=5)
        self.assertEqual(transport.request("GET", "/ok"), {"ok": True})
        self.assertEqual(_Handler.seen[-1], ("/ok", "Bearer tok"))
        with self.assertRaises(ConfluenceError) as ctx:
            transport.request("GET", "/redir")
        self.assertIn("302", str(ctx.exception))


class CliTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.fake = FakeConfluence()
        self.fake.add_page("100", "DOCS", "Home", OLD, version=3)
        self.profiles = self.write_profiles()
        self.env = {"SCRIBE_STATE_DIR": str(self.base / "state"), "SCRIBE_ACTOR": "demo"}
        self.body = self.base / "body.md"
        self.body.write_text("new text", encoding="utf-8")
        patcher = mock.patch.object(confluence_cli, "open_transport", lambda *_: self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_cli(self, *argv: str) -> tuple[int, dict]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.run(
                ["confluence", *argv, "--profiles", str(self.profiles), "--profile", "synthetic"], environ=self.env
            )
        return code, json.loads(out.getvalue())

    def test_update_defaults_to_dry_run_and_apply_is_explicit(self) -> None:
        args = (
            "update",
            "--space",
            "DOCS",
            "--page-id",
            "100",
            "--body-file",
            str(self.body),
            "--expected-version",
            "3",
        )
        code, report = self.run_cli(*args)
        self.assertEqual((code, report["mode"]), (0, "dry-run"))
        self.assertEqual(self.fake.writes, [])
        code, report = self.run_cli(*args, "--apply")
        self.assertEqual((code, report["mode"], report["counts"]), (0, "apply", {"applied": 1}))
        self.assertEqual(self.fake.pages["100"]["version"]["number"], 4)

    def test_stale_expected_version_exits_4_and_unlisted_space_exits_3_without_a_request(self) -> None:
        code, report = self.run_cli(
            "update",
            "--space",
            "DOCS",
            "--page-id",
            "100",
            "--body-file",
            str(self.body),
            "--expected-version",
            "1",
            "--apply",
        )
        self.assertEqual((code, report["conflict"]), (4, True))
        self.fake.calls.clear()
        code, report = self.run_cli(
            "create", "--space", "SECRET", "--title", "T", "--body-file", str(self.body), "--apply"
        )
        self.assertEqual((code, report["allowed"]), (3, False))
        self.assertEqual(self.fake.calls, [])

    def test_attach_from_file(self) -> None:
        data = self.base / "diagram.bin"
        data.write_bytes(b"\x00\x01")
        code, report = self.run_cli("attach", "--space", "DOCS", "--page-id", "100", "--file", str(data), "--apply")
        self.assertEqual((code, report["ok"]), (0, True))
        self.assertEqual(report["actions"][0]["preview"]["filename"], "diagram.bin")

    def test_symlinked_body_file_is_refused(self) -> None:
        link = self.base / "link.md"
        link.symlink_to(self.body)
        argv = ["confluence", "create", "--space", "DOCS", "--title", "T", "--body-file", str(link)]
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = cli.run([*argv, "--profiles", str(self.profiles), "--profile", "synthetic"], environ=self.env)
        self.assertEqual(code, 1)
        self.assertEqual(self.fake.writes, [])


if __name__ == "__main__":
    unittest.main()
