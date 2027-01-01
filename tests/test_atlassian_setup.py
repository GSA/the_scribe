from __future__ import annotations

import os

from support import TempDirTestCase

from scribe.atlassian_setup import confluence_payload, env_file_values, jira_payload, read_env_file
from scribe.confluence.credentials import parse_credentials
from scribe.errors import ConfigError
from scribe.jira_credentials import parse_jira_credentials


class PayloadTests(TempDirTestCase):
    def test_jira_payloads_load_with_the_writer_parser(self) -> None:
        basic = jira_payload("https://jira.example.org/", "user@example.org", "synthetic-token")
        self.assertEqual(basic["auth"]["type"], "basic")
        self.assertTrue(parse_jira_credentials(basic).auth_header.startswith("Basic "))
        bearer = jira_payload("https://jira.example.org", None, "synthetic-token")
        self.assertEqual(parse_jira_credentials(bearer).auth_header, "Bearer synthetic-token")

    def test_confluence_payload_loads_with_the_writer_parser(self) -> None:
        payload = confluence_payload("https://wiki.example.org/wiki", "user@example.org", "synthetic-token")
        creds = parse_credentials(payload)
        self.assertEqual((creds.username, creds.base_url), ("user@example.org", "https://wiki.example.org/wiki"))
        self.assertNotIn("username", confluence_payload("https://wiki.example.org", None, "t"))

    def test_invalid_values_are_refused(self) -> None:
        with self.assertRaises(ConfigError):
            jira_payload("http://jira.example.org", "u@example.org", "t")
        with self.assertRaises(ConfigError):
            confluence_payload("https://u:p@wiki.example.org", None, "t")
        with self.assertRaises(ConfigError):
            jira_payload("https://jira.example.org", None, "two\nlines")


class EnvFileTests(TempDirTestCase):
    def write(self, text: str):
        path = self.base / "source.env"
        path.write_text(text, encoding="utf-8")
        return path

    def test_parses_quotes_export_and_comments_without_modifying_the_file(self) -> None:
        path = self.write(
            '# comment\nexport JIRA_BASE_URL="https://jira.example.org"\nJIRA_EMAIL=user@example.org  # me\n'
            "JIRA_API_TOKEN='synthetic-token'\nOTHER=1\n"
        )
        before = (path.read_bytes(), os.stat(path).st_mtime_ns)
        values = env_file_values("jira", read_env_file(path))
        self.assertEqual(
            values,
            {"base_url": "https://jira.example.org", "email": "user@example.org", "token": "synthetic-token"},
        )
        self.assertEqual((path.read_bytes(), os.stat(path).st_mtime_ns), before)

    def test_prefix_override_and_missing_keys(self) -> None:
        env = read_env_file(self.write("WIKI_API_TOKEN=t\n"))
        self.assertEqual(env_file_values("confluence", env, "WIKI"), {"token": "t"})
        with self.assertRaises(ConfigError):
            env_file_values("confluence", env)
        with self.assertRaises(ConfigError):
            read_env_file(self.base / "missing.env")

    def test_quoted_values_with_trailing_comments_import_cleanly(self) -> None:
        path = self.write(
            "JIRA_BASE_URL='https://jira.example.org' # site\n"
            'JIRA_API_TOKEN="tok#en" # mine\n'
            "JIRA_EMAIL=u@example.org # me\n"
        )
        values = env_file_values("jira", read_env_file(path))
        self.assertEqual(values["base_url"], "https://jira.example.org")
        self.assertEqual((values["token"], values["email"]), ("tok#en", "u@example.org"))
