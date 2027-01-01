from __future__ import annotations

import email
import email.policy
import unittest

from scribe.email_compose import MessageSpec, build_mime, cui_markings
from scribe.errors import GateError


class CuiMarkingTests(unittest.TestCase):
    def test_detects_common_banners_and_portion_markings(self) -> None:
        for text in (
            "CUI",
            "Banner: CUI//SP-PRVCY",
            "(CUI) first paragraph",
            "Controlled Unclassified Information",
            "FOR OFFICIAL USE ONLY",
            "FOUO",
            "SBU",
            "[SBU] notes",
            "Sensitive but unclassified",
            "CONTROLLED//SP-PRVCY",
            "Banner line\nCONTROLLED\nbody",
            "(CONTROLLED) paragraph",
            "C\u200bUI//SP-EXPT",  # zero-width character inside
            "\uff23\uff35\uff29",  # fullwidth letters
        ):
            self.assertTrue(cui_markings(text), text)

    def test_ordinary_text_is_not_marked(self) -> None:
        for text in (
            "Hello team, the cuisine plan is attached.",
            "Discuss the lawsuit schedule",
            "",
            "Keep the controlled vocabulary small.",
            "Access is controlled by the badge office.",
        ):
            self.assertEqual(cui_markings(text), [], text)

    def test_reports_marking_kinds_not_content(self) -> None:
        kinds = cui_markings("hello", "CUI//SP-PRVCY secret details")
        self.assertTrue(kinds)
        self.assertTrue(all("secret" not in kind for kind in kinds))


class BuildMimeTests(unittest.TestCase):
    def parse(self, raw: bytes):
        return email.message_from_bytes(raw, policy=email.policy.default)

    def test_builds_plain_text_utf8_message(self) -> None:
        spec = MessageSpec(
            to=("a@example.org",), cc=("b@example.net",), bcc=("c@example.org",), subject="Héllo", body="Body é"
        )
        msg = self.parse(build_mime(spec))
        self.assertEqual(msg["To"], "a@example.org")
        self.assertEqual(msg["Cc"], "b@example.net")
        self.assertEqual(msg["Bcc"], "c@example.org")
        self.assertEqual(msg["Subject"], "Héllo")
        self.assertEqual(msg.get_content().strip(), "Body é")

    def test_header_injection_is_refused(self) -> None:
        for subject in ("Hi\r\nBcc: x@example.org", "Hi\nthere", "Hi\x00"):
            with self.assertRaises(GateError):
                build_mime(MessageSpec(to=("a@example.org",), subject=subject, body="x"))

    def test_requires_recipient_subject_and_bounded_body(self) -> None:
        with self.assertRaises(GateError):
            build_mime(MessageSpec(to=(), subject="s", body="x"))
        with self.assertRaises(GateError):
            build_mime(MessageSpec(to=("a@example.org",), subject="", body="x"))
        with self.assertRaises(GateError):
            build_mime(MessageSpec(to=("a@example.org",), subject="s", body="x" * (1024 * 1024 + 1)))
