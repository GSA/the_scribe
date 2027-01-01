from __future__ import annotations

import contextlib
import io
import json
import stat
import threading
import unittest.mock
import urllib.parse
import urllib.request

from google_fakes import FakeTransport, json_response
from support import TempDirTestCase

from scribe.auth_cli import run_auth
from scribe.cli import build_parser
from scribe.errors import ConfigError

MODIFY = "https://www.googleapis.com/auth/gmail.modify"


class FakePrompter:
    def __init__(self, answers=(), secrets=(), confirm=False) -> None:
        self.answers, self.secrets, self.confirm_result = list(answers), list(secrets), confirm
        self.asked: list[str] = []

    def ask(self, label):
        self.asked.append(label)
        return self.answers.pop(0)

    def ask_secret(self, label):
        self.asked.append(label)
        return self.secrets.pop(0)

    def confirm(self, label):
        self.asked.append(label)
        return self.confirm_result


def browser(url: str) -> bool:
    params = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    target = params["redirect_uri"] + "?" + urllib.parse.urlencode({"code": "synthetic-code", "state": params["state"]})
    threading.Thread(target=lambda: urllib.request.urlopen(target, timeout=5).read(), daemon=True).start()  # noqa: S310
    return True


class AuthCliTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.cfg = self.base / "cfg"
        self.env = {"SCRIBE_CONFIG_DIR": str(self.cfg)}

    def invoke(self, *argv, stdin="", **kw):
        out = io.StringIO()
        args = build_parser().parse_args(["auth", *argv])
        code = run_auth(args, self.env, stdin=io.StringIO(stdin), out=out, **kw)
        return code, out.getvalue()

    def test_setup_jira_from_prompts_writes_private_file_without_echoing_the_token(self) -> None:
        prompter = FakePrompter(["https://jira.example.org", "user@example.org"], ["synthetic-jira-token"])
        code, out = self.invoke("setup", "jira", prompter=prompter)
        path = self.cfg / "jira-credentials.local.json"
        self.assertEqual(code, 0)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.cfg.stat().st_mode), 0o700)
        self.assertEqual(json.loads(path.read_text())["auth"]["type"], "basic")
        self.assertNotIn("synthetic-jira-token", out)

    def test_token_can_come_from_stdin_and_never_from_an_argument(self) -> None:
        code, _ = self.invoke(
            "setup", "confluence", "--base-url", "https://wiki.example.org/wiki", "--email", "",
            "--token-stdin", stdin="synthetic-wiki-token\n", prompter=FakePrompter(),
        )  # fmt: skip
        payload = json.loads((self.cfg / "confluence.credentials.local.json").read_text())
        self.assertEqual((code, payload["token"]), (0, "synthetic-wiki-token"))
        self.assertNotIn("username", payload)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            build_parser().parse_args(["auth", "setup", "jira", "--token", "x"])

    def test_import_from_env_file_copies_values_and_leaves_the_source_untouched(self) -> None:
        source = self.base / "read-only.env"
        source.write_text(
            "JIRA_BASE_URL=https://jira.example.org\nJIRA_EMAIL=user@example.org\nJIRA_API_TOKEN=synthetic-jira-token\n"
        )
        source.chmod(0o640)
        before = source.read_bytes()
        code, _ = self.invoke("setup", "jira", "--from-env-file", str(source), prompter=FakePrompter())
        self.assertEqual(code, 0)
        self.assertEqual((source.read_bytes(), stat.S_IMODE(source.stat().st_mode)), (before, 0o640))
        target = self.cfg / "jira-credentials.local.json"
        self.assertEqual(json.loads(target.read_text())["auth"]["password"], "synthetic-jira-token")
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)

    def test_existing_file_is_kept_unless_confirmed(self) -> None:
        args = ("setup", "jira", "--base-url", "https://jira.example.org", "--email", "", "--token-stdin")
        self.invoke(*args, stdin="first\n", prompter=FakePrompter())
        target = self.cfg / "jira-credentials.local.json"
        prompter = FakePrompter(confirm=False)
        with self.assertRaises(ConfigError):
            self.invoke(*args, stdin="second\n", prompter=prompter)
        self.assertEqual(json.loads(target.read_text())["auth"]["token"], "first")
        self.invoke(*args, "--yes", stdin="third\n", prompter=FakePrompter())
        self.assertEqual(json.loads(target.read_text())["auth"]["token"], "third")

    def test_google_login_writes_credentials_via_loopback_and_fake_token_endpoint(self) -> None:
        secrets_file = self.base / "client.json"
        secrets_file.write_text(json.dumps({"installed": {"client_id": "synthetic.apps.example.org",
                                                           "client_secret": "synthetic-secret"}}))  # fmt: skip
        transport = FakeTransport(
            json_response(200, {"access_token": "a", "refresh_token": "synthetic-refresh", "scope": MODIFY})
        )
        code, out = self.invoke(
            "login", "google", "--client-secrets-file", str(secrets_file),
            prompter=FakePrompter(), transport=transport, open_browser=browser,
        )  # fmt: skip
        path = self.cfg / "google-write.local.json"
        saved = json.loads(path.read_text())
        self.assertEqual((code, saved["scopes"], stat.S_IMODE(path.stat().st_mode)), (0, [MODIFY], 0o600))
        self.assertNotIn("synthetic-refresh", out)

    def test_file_created_during_login_is_not_replaced_without_confirmation(self) -> None:
        secrets_file = self.base / "client.json"
        secrets_file.write_text(json.dumps({"installed": {"client_id": "c", "client_secret": "s"}}))
        target = self.cfg / "google-write.local.json"

        def racing_browser(url: str) -> bool:
            self.cfg.mkdir(mode=0o700, exist_ok=True)
            target.write_text("{}")
            target.chmod(0o600)
            return browser(url)

        transport = FakeTransport(json_response(200, {"refresh_token": "synthetic-refresh", "scope": MODIFY}))
        with self.assertRaises(ConfigError):
            self.invoke(
                "login", "google", "--client-secrets-file", str(secrets_file),
                prompter=FakePrompter(confirm=False), transport=transport, open_browser=racing_browser,
            )  # fmt: skip
        self.assertEqual(target.read_text(), "{}")

    def test_status_exit_code_reflects_credential_state(self) -> None:
        code, out = self.invoke("status", "jira")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["services"][0]["state"], "missing")


if __name__ == "__main__":
    unittest.main()
