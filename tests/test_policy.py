from __future__ import annotations

import unittest

from support import profiles_payload

from scribe.errors import PolicyRefusal
from scribe.policy import Policy
from scribe.profiles import parse_profiles


class PolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = Policy(parse_profiles(profiles_payload()).select("synthetic"))
        self.empty = Policy(parse_profiles(profiles_payload(bare={})).select("bare"))

    def test_jira_issue_and_project_must_be_allowlisted(self) -> None:
        self.assertEqual(self.policy.check_jira_target("DEMO-12"), "DEMO")
        self.assertEqual(self.policy.check_jira_target("SAMPLE"), "SAMPLE")
        for bad in ("OTHER-1", "demo-1", "DEMO-", "DEMO-1/../X-1", ""):
            with self.subTest(bad=bad), self.assertRaises(PolicyRefusal):
                self.policy.check_jira_target(bad)

    def test_confluence_space_must_be_allowlisted(self) -> None:
        self.policy.check_confluence_space("DOCS")
        with self.assertRaises(PolicyRefusal):
            self.policy.check_confluence_space("docs")
        with self.assertRaises(PolicyRefusal):
            self.policy.check_confluence_space("ELSEWHERE")

    def test_email_recipients_match_exact_domain_and_one_bad_refuses_all(self) -> None:
        self.policy.check_email_recipients(["a@example.org", "B@Example.NET"])
        for bad in (
            ["a@example.org", "b@other.example"],
            ["a@sub.example.org"],
            ["a@example.org.evil.example"],
            ["a@example.org,b@other.example"],
            ["Name <a@example.org>"],
            ["a@@example.org"],
            ["example.org"],
            [],
        ):
            with self.subTest(bad=bad), self.assertRaises(PolicyRefusal):
                self.policy.check_email_recipients(bad)

    def test_empty_allowlists_refuse_everything(self) -> None:
        with self.assertRaises(PolicyRefusal):
            self.empty.check_jira_target("DEMO-1")
        with self.assertRaises(PolicyRefusal):
            self.empty.check_confluence_space("DOCS")
        with self.assertRaises(PolicyRefusal):
            self.empty.check_email_recipients(["a@example.org"])

    def test_wildcard_allows_any_valid_target(self) -> None:
        wild = Policy(
            parse_profiles(
                profiles_payload(
                    w={
                        "jira": {"allow_projects": ["*"]},
                        "confluence": {"allow_spaces": ["*"]},
                        "email": {"allow_recipient_domains": ["*"]},
                        "gmail": {"protected_labels": ["Keep-Forever"]},
                    }
                )
            ).select("w")
        )
        self.assertEqual(wild.check_jira_target("ANY-5"), "ANY")
        self.assertEqual(wild.check_confluence_space("~person"), "~person")
        self.assertEqual(wild.check_email_recipients(["a@Other.example"]), ["a@other.example"])
        with self.assertRaises(PolicyRefusal):
            wild.check_gmail_labels(["keep-forever"])

    def test_wildcard_still_refuses_malformed_targets(self) -> None:
        wild = Policy(
            parse_profiles(
                profiles_payload(
                    w={
                        "jira": {"allow_projects": ["*"]},
                        "confluence": {"allow_spaces": ["*"]},
                        "email": {"allow_recipient_domains": ["*"]},
                    }
                )
            ).select("w")
        )
        for bad in ("demo-1", "DEMO-", "DEMO-1/../X-1", "", "*"):
            with self.subTest(jira=bad), self.assertRaises(PolicyRefusal):
                wild.check_jira_target(bad)
        for bad in ("", "../x", "a b", "*"):
            with self.subTest(space=bad), self.assertRaises(PolicyRefusal):
                wild.check_confluence_space(bad)
        for bad in (["Name <a@example.org>"], ["example.org"], ["a@-bad-.example"], ["a@nodot"], ["a@*"], []):
            with self.subTest(email=bad), self.assertRaises(PolicyRefusal):
                wild.check_email_recipients(bad)

    def test_protected_gmail_labels_are_case_insensitive(self) -> None:
        self.policy.check_gmail_labels(["Receipts"])
        with self.assertRaises(PolicyRefusal):
            self.policy.check_gmail_labels(["receipts", "KEEP-FOREVER"])
