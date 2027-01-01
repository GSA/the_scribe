from __future__ import annotations

import os

from support import SYNTHETIC_PROFILE, TempDirTestCase, profiles_payload

from scribe.errors import ConfigError
from scribe.profiles import load_profiles, parse_profiles


class ProfileLoadingTests(TempDirTestCase):
    def test_loads_allowlists_from_private_file(self) -> None:
        manifest = load_profiles(self.write_profiles())
        profile = manifest.select("synthetic")
        self.assertEqual(profile.jira_allow_projects, frozenset({"DEMO", "SAMPLE"}))
        self.assertEqual(profile.confluence_allow_spaces, frozenset({"DOCS", "~sandbox"}))
        self.assertEqual(profile.email_allow_recipient_domains, frozenset({"example.org", "example.net"}))
        self.assertEqual(profile.gmail_protected_labels, frozenset({"keep-forever", "inbox"}))

    def test_cui_recipient_domains_are_exact_and_default_empty(self) -> None:
        self.assertEqual(
            load_profiles(self.write_profiles()).select("synthetic").email_allow_cui_recipient_domains, frozenset()
        )
        for bad in ("*", "*.example.org", "a@example.org"):
            payload = profiles_payload(synthetic={"email": {"allow_cui_recipient_domains": [bad]}})
            with self.assertRaises(ConfigError):
                parse_profiles(payload)
        ok = parse_profiles(profiles_payload(synthetic={"email": {"allow_cui_recipient_domains": ["Example.org"]}}))
        self.assertEqual(ok.select("synthetic").email_allow_cui_recipient_domains, frozenset({"example.org"}))

    def test_group_readable_profile_file_is_refused(self) -> None:
        with self.assertRaises(ConfigError):
            load_profiles(self.write_profiles(mode=0o640))

    def test_symlinked_profile_file_is_refused(self) -> None:
        real = self.write_profiles()
        link = self.base / "link.json"
        os.symlink(real, link)
        with self.assertRaises(ConfigError):
            load_profiles(link)

    def test_missing_connector_sections_allow_nothing(self) -> None:
        profile = parse_profiles(profiles_payload(bare={})).select("bare")
        self.assertEqual(profile.jira_allow_projects, frozenset())
        self.assertEqual(profile.email_allow_recipient_domains, frozenset())

    def test_wildcards_and_unknown_keys_are_rejected(self) -> None:
        for bad in (
            {"jira": {"allow_projects": ["DEM*"]}},
            {"confluence": {"allow_spaces": ["D*"]}},
            {"gmail": {"protected_labels": ["*"]}},
            {"email": {"allow_recipient_domains": ["*.example.org"]}},
            {"email": {"allow_recipient_domains": ["user@example.org"]}},
            {"jira": {"allow_projects": "DEMO"}},
            {"jira": {"allow_project": ["DEMO"]}},
            {"unknown": {}},
        ):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                parse_profiles(profiles_payload(p=bad))

    def test_explicit_wildcard_is_accepted_for_scope_lists(self) -> None:
        profile = parse_profiles(
            profiles_payload(
                p={
                    "jira": {"allow_projects": ["*"]},
                    "confluence": {"allow_spaces": ["*"]},
                    "email": {"allow_recipient_domains": ["*"]},
                }
            )
        ).select("p")
        self.assertEqual(profile.jira_allow_projects, frozenset({"*"}))
        self.assertEqual(profile.confluence_allow_spaces, frozenset({"*"}))
        self.assertEqual(profile.email_allow_recipient_domains, frozenset({"*"}))

    def test_schema_and_default_profile_are_checked(self) -> None:
        with self.assertRaises(ConfigError):
            parse_profiles({"schema": "other/v1", "profiles": {"p": SYNTHETIC_PROFILE}})
        with self.assertRaises(ConfigError):
            parse_profiles({**profiles_payload(), "default_profile": "missing"})
        manifest = parse_profiles({**profiles_payload(), "default_profile": "synthetic"})
        self.assertEqual(manifest.select(None).name, "synthetic")
        with self.assertRaises(ConfigError):
            parse_profiles(profiles_payload(a={}, b={})).select(None)
