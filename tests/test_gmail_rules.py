from __future__ import annotations

import json

from support import TempDirTestCase

from scribe.errors import ConfigError
from scribe.gmail_cleanup.rules import load_rules, parse_rules, rules_digest


def _rule(**kw):
    base = {"name": "promos", "query": "from:news@example.org", "min_age_days": 30, "action": "archive"}
    base.update(kw)
    return base


def _payload(*rules):
    return {"schema": "scribe.gmail-rules/v1", "rules": list(rules) or [_rule()]}


class RuleParsingTests(TempDirTestCase):
    def test_valid_rules_get_a_default_batch_cap(self) -> None:
        rules = parse_rules(_payload(_rule(), _rule(name="lbl", action="label", label="Cleaned", max_batch=5)))
        self.assertEqual([r.name for r in rules], ["promos", "lbl"])
        self.assertEqual(rules[0].max_batch, 100)
        self.assertEqual((rules[1].label, rules[1].max_batch), ("Cleaned", 5))

    def test_unsafe_queries_are_refused(self) -> None:
        for query in (
            "",
            "   ",
            "in:inbox",
            "is:read",
            "*",
            "label:inbox",
            "category:primary",
            "has:attachment",
            "-from:a@example.org",
            "from:*",
            "from:a@example.org OR in:inbox",
            "from:{a@example.org b@example.org}",
            "from:a@example.org) (in:anywhere",
            "from:a@example.org in:anywhere",
            "from:a@example.org in:trash",
            "x" * 600,
        ):
            with self.subTest(query=query), self.assertRaises(ConfigError):
                parse_rules(_payload(_rule(query=query)))

    def test_narrowing_queries_are_accepted(self) -> None:
        for query in (
            "from:news@example.org",
            'subject:"weekly digest" -is:starred',
            "list:lists.example.org has:attachment",
            "category:promotions",
            "label:Receipts from:(a@example.org)",
        ):
            with self.subTest(query=query):
                parse_rules(_payload(_rule(query=query)))

    def test_other_invalid_fields_are_refused(self) -> None:
        for bad in (
            _rule(action="delete"),
            _rule(min_age_days=0),
            _rule(min_age_days="30"),
            _rule(max_batch=0),
            _rule(max_batch=10_000),
            _rule(name="Bad Name"),
            _rule(label="Cleaned"),  # label only with the label action
            _rule(action="label"),  # label action needs a label
            _rule(extra=1),
            {k: v for k, v in _rule().items() if k != "min_age_days"},
        ):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                parse_rules(_payload(bad))

    def test_duplicate_names_empty_rule_list_and_wrong_schema_are_refused(self) -> None:
        with self.assertRaises(ConfigError):
            parse_rules(_payload(_rule(), _rule()))
        with self.assertRaises(ConfigError):
            parse_rules({"schema": "scribe.gmail-rules/v1", "rules": []})
        with self.assertRaises(ConfigError):
            parse_rules({"schema": "other", "rules": [_rule()]})

    def test_load_requires_a_private_file(self) -> None:
        path = self.base / "rules.json"
        path.write_text(json.dumps(_payload()), encoding="utf-8")
        path.chmod(0o644)
        with self.assertRaises(ConfigError):
            load_rules(path)
        path.chmod(0o600)
        self.assertEqual(len(load_rules(path)), 1)

    def test_digest_changes_with_any_rule_change(self) -> None:
        a = rules_digest(parse_rules(_payload()), ("keep",))
        self.assertEqual(a, rules_digest(parse_rules(_payload()), ("keep",)))
        self.assertNotEqual(a, rules_digest(parse_rules(_payload(_rule(min_age_days=31))), ("keep",)))
        self.assertNotEqual(a, rules_digest(parse_rules(_payload()), ("keep", "more")))
