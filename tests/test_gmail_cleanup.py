from __future__ import annotations

from google_fakes import USER_LABELS, FakeGmailService
from support import TempDirTestCase, profiles_payload

from scribe.errors import ConfigError, PolicyRefusal
from scribe.gmail_cleanup.engine import build_plan, plan_digest, run_cleanup
from scribe.gmail_cleanup.rules import parse_rules
from scribe.gmail_cleanup.undo import run_undo
from scribe.ledger import Ledger
from scribe.policy import Policy
from scribe.profiles import parse_profiles


def _rules(*rules):
    return parse_rules({"schema": "scribe.gmail-rules/v1", "rules": list(rules)})


def _rule(**kw):
    base = {"name": "promos", "query": "from:news@example.org", "min_age_days": 30, "action": "archive"}
    base.update(kw)
    return base


# Profile protects Keep-Forever; INBOX is protected in the shared synthetic profile, so use a custom one here.
def _policy(protected=("Keep-Forever",)):
    payload = profiles_payload(synthetic={"gmail": {"protected_labels": list(protected)}})
    return Policy(parse_profiles(payload).select("synthetic"))


class CleanupTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.ledger = Ledger(self.base / "state" / "actions.jsonl")
        self.policy = _policy()
        self.messages = {
            "m1": ({"INBOX", "UNREAD"}, "example.org"),
            "m2": ({"INBOX"}, "example.org"),
            "m3": ({"INBOX", "Label_1"}, "example.org"),  # user-protected label
            "m4": ({"INBOX", "STARRED"}, "example.net"),  # built-in protected
            "m5": ({"Label_2"}, "example.net"),  # already archived
        }
        self.fake = FakeGmailService(self.messages, lambda q: ["m1", "m2", "m3", "m4", "m5"])
        self.client = self.fake.client()

    def cleanup(self, rules, *, apply=False, client=None, policy=None):
        return run_cleanup(
            rules,
            client=client or self.client,
            policy=policy or self.policy,
            ledger=self.ledger,
            actor="synthetic-operator",
            apply=apply,
            reviewed_digest=plan_digest(rules, policy or self.policy),
        )

    def test_dry_run_reports_counts_by_rule_and_domain_and_changes_nothing(self) -> None:
        out = self.cleanup(_rules(_rule()))
        rule = out["gmail"]["rules"][0]
        self.assertEqual(out["mode"], "dry-run")
        self.assertEqual((rule["name"], rule["action"], rule["matched"]), ("promos", "archive", 2))
        self.assertEqual(rule["by_sender_domain"], {"example.org": 2})
        self.assertEqual(rule["excluded_protected"], 2)
        self.assertEqual(rule["already_done"], 1)
        self.assertEqual(self.fake.modifications, [])
        self.assertFalse(self.ledger.path.exists())
        self.assertIn("rules_digest", out["gmail"])

    def test_effective_query_carries_age_and_protected_exclusions(self) -> None:
        self.cleanup(_rules(_rule()))
        (query,) = self.fake.queries
        for part in (
            "from:news@example.org",
            "older_than:30d",
            "in:inbox",
            "-is:starred",
            "-is:important",
            "-label:Keep-Forever",
        ):
            self.assertIn(part, query)

    def test_protected_messages_are_dropped_even_when_search_returns_them(self) -> None:
        self.cleanup(_rules(_rule()), apply=True)
        touched = {i for ids, _, _ in self.fake.modifications for i in ids}
        self.assertEqual(touched, {"m1", "m2"})
        self.assertEqual(self.fake.labels["m3"], {"INBOX", "Label_1"})
        self.assertEqual(self.fake.labels["m4"], {"INBOX", "STARRED"})

    def test_max_batch_caps_and_reports_truncation(self) -> None:
        out = self.cleanup(_rules(_rule(max_batch=1)), apply=True)
        rule = out["gmail"]["rules"][0]
        self.assertEqual((rule["matched"], rule["capped"]), (1, True))
        self.assertEqual(sum(len(ids) for ids, _, _ in self.fake.modifications), 1)

    def test_actions_map_to_label_deltas(self) -> None:
        cases = {
            "archive": ({"action": "archive"}, [], ["INBOX"]),
            "mark-read": ({"action": "mark-read"}, [], ["UNREAD"]),
            "trash": ({"action": "trash"}, ["TRASH"], []),
            "label": ({"action": "label", "label": "Cleaned"}, ["Label_3"], []),
        }
        for name, (spec, add, remove) in cases.items():
            with self.subTest(action=name):
                fake = FakeGmailService({"m1": ({"INBOX", "UNREAD"}, "example.org")}, lambda q: ["m1"])
                self.cleanup(_rules(_rule(**spec)), apply=True, client=fake.client())
                self.assertEqual(fake.modifications, [(["m1"], add, remove)])

    def test_unknown_label_target_is_a_config_error_before_any_write(self) -> None:
        with self.assertRaises(ConfigError):
            self.cleanup(_rules(_rule(action="label", label="Nope")), apply=True)
        self.assertEqual(self.fake.modifications, [])

    def test_protected_labels_refuse_before_any_network_call(self) -> None:
        # archiving removes INBOX; labeling with a protected name is also refused
        for policy, rule in (
            (_policy(("inbox",)), _rule()),
            (_policy(), _rule(action="label", label="Keep-Forever")),
            (_policy(()), _rule(action="label", label="STARRED")),
            (_policy(()), _rule(action="label", label="Important")),
        ):
            with self.subTest(rule=rule), self.assertRaises(PolicyRefusal):
                self.cleanup(_rules(rule), apply=True, policy=policy)
        self.assertEqual(self.fake.queries, [])
        self.assertEqual(self.fake.modifications, [])

    def test_label_rules_search_past_already_labeled_mail(self) -> None:
        self.cleanup(_rules(_rule(action="label", label="Cleaned")))
        self.assertIn("-label:Cleaned", self.fake.queries[0])

    def test_first_matching_rule_claims_a_message(self) -> None:
        fake = FakeGmailService({"m1": ({"INBOX", "UNREAD"}, "example.org")}, lambda q: ["m1"])
        out = self.cleanup(_rules(_rule(), _rule(name="second", action="trash")), apply=True, client=fake.client())
        self.assertEqual(fake.modifications, [(["m1"], [], ["INBOX"])])
        self.assertEqual(out["gmail"]["rules"][1]["claimed_by_earlier"], 1)

    def test_apply_writes_ledger_records_without_content_and_run_can_be_undone(self) -> None:
        out = self.cleanup(
            _rules(_rule(), _rule(name="read", action="mark-read", query="from:other@example.org")), apply=True
        )
        run_id = out["batch_id"]
        records = self.ledger.read()
        self.assertTrue(records and all(r["batch_id"] == run_id and r["status"] == "applied" for r in records))
        self.assertEqual(records[0]["connector"], "gmail")
        self.assertEqual(self.fake.labels["m1"], {"UNREAD"})  # archived by the first rule
        report = run_undo(
            run_id, client=self.client, policy=self.policy, ledger=self.ledger, actor="synthetic-operator", apply=True
        )
        self.assertTrue(report.ok)
        self.assertEqual(self.fake.labels["m1"], {"INBOX", "UNREAD"})
        self.assertEqual(self.fake.labels["m2"], {"INBOX"})

    def test_undo_dry_run_changes_nothing_and_second_undo_skips_done_work(self) -> None:
        run_id = self.cleanup(_rules(_rule()), apply=True)["batch_id"]
        before = len(self.fake.modifications)
        undo_args = dict(client=self.client, policy=self.policy, ledger=self.ledger, actor="synthetic-operator")
        preview = run_undo(run_id, apply=False, **undo_args)
        self.assertEqual([a.status for a in preview.actions], ["planned"])
        self.assertEqual(len(self.fake.modifications), before)
        run_undo(run_id, apply=True, **undo_args)
        again = run_undo(run_id, apply=True, **undo_args)
        self.assertEqual(again.actions, [])
        self.assertEqual(len(self.fake.modifications), before + 1)

    def test_undo_of_an_unknown_run_is_an_error(self) -> None:
        with self.assertRaises(ConfigError):
            run_undo("deadbeef", client=self.client, policy=self.policy, ledger=self.ledger, actor="a", apply=True)

    def test_undo_skips_messages_starred_or_protected_since_the_cleanup(self) -> None:
        out = self.cleanup(_rules(_rule()), apply=True)
        self.fake.labels["m1"].add("STARRED")  # the owner starred it after cleanup
        self.fake.labels["m2"].add("Label_1")  # and protected this one
        preview = run_undo(
            out["batch_id"], client=self.client, policy=self.policy, ledger=self.ledger, actor="a", apply=False
        ).to_dict()
        self.assertEqual(preview["actions"][0]["preview"]["skipped_protected"], 2)
        run_undo(out["batch_id"], client=self.client, policy=self.policy, ledger=self.ledger, actor="a", apply=True)
        self.assertNotIn("INBOX", self.fake.labels["m1"])
        self.assertNotIn("INBOX", self.fake.labels["m2"])
        self.assertEqual(self.ledger.read()[-1]["after"], {"restored": 0, "missing": 0, "skipped_protected": 2})

    def test_messages_deleted_since_the_run_are_reported_missing_on_undo(self) -> None:
        out = self.cleanup(_rules(_rule()), apply=True)
        del self.fake.labels["m1"]
        run_undo(out["batch_id"], client=self.client, policy=self.policy, ledger=self.ledger, actor="a", apply=True)
        self.assertEqual(self.ledger.read()[-1]["after"], {"restored": 1, "missing": 1, "skipped_protected": 0})
        self.assertIn("INBOX", self.fake.labels["m2"])

    def test_search_follows_pagination_and_fetches_no_subjects(self) -> None:
        self.fake.page_size = 2
        self.cleanup(_rules(_rule()))
        gets = [r.url for r in self.fake.requests if "/messages/m" in r.url]
        self.assertTrue(gets and all("fields=" in url and "metadataHeaders=From" in url for url in gets))
        self.assertGreater(sum("/messages?" in r.url for r in self.fake.requests), 1)

    def test_partial_failure_is_audited_and_the_applied_part_stays_undoable(self) -> None:
        many = {f"m{i}": ({"INBOX"}, "example.org") for i in range(150)}
        fake = FakeGmailService(many, lambda q: list(many))
        client = fake.client()
        fake.fail_on_call = 2
        out = self.cleanup(_rules(_rule(max_batch=150)), apply=True, client=client)
        self.assertEqual([a["status"] for a in out["actions"]], ["applied", "failed"])
        fake.fail_on_call = None
        run_undo(out["batch_id"], client=client, policy=self.policy, ledger=self.ledger, actor="a", apply=True)
        self.assertEqual(sum("INBOX" in v for v in fake.labels.values()), 150)
        self.assertNotIn("private text", self.ledger.path.read_text())

    def test_ledger_and_preview_never_hold_subjects_or_bodies(self) -> None:
        out = self.cleanup(_rules(_rule()), apply=True)
        text = self.ledger.path.read_text() + str(out)
        self.assertNotIn("subject", text.lower().replace("subject:", ""))

    def test_build_plan_with_nothing_matched_has_no_actions(self) -> None:
        client = FakeGmailService({}, lambda q: []).client()
        plan = build_plan(_rules(_rule()), client=client, policy=self.policy)
        self.assertEqual(plan.actions, [])
        out = self.cleanup(_rules(_rule()), apply=True, client=client)
        self.assertEqual(out["actions"], [])
        self.assertTrue(out["ok"])


def _label_aware_search(fake: FakeGmailService, order: list[str]):
    """Newest-first search that honors `-label:Name` terms the way Gmail does (by label name, not by ID)."""
    ids_by_name = {label["name"]: label["id"] for label in USER_LABELS}

    def matches(query: str) -> list[str]:
        excluded = {ids_by_name[t.removeprefix("-label:")] for t in query.split() if t.startswith("-label:")}
        return [m for m in order if not excluded & fake.labels[m]]

    return matches


class CappedLabelRunTests(TempDirTestCase):
    """The_scribe#z4mx: repeated capped `label` runs must reach older matches, each exactly once, then stop."""

    def setUp(self) -> None:
        super().setUp()
        self.ledger = Ledger(self.base / "state" / "actions.jsonl")
        self.policy = _policy()
        self.order = ["m1", "m2", "m3", "m4"]  # newest first, all eligible
        self.messages = {m: ({"INBOX"}, "example.org") for m in self.order}
        self.fake = FakeGmailService(self.messages, lambda q: [])
        self.client = self.fake.client()
        self.fake.matches = _label_aware_search(self.fake, self.order)
        self.rules = _rules(_rule(action="label", label="Cleaned", max_batch=1))

    def run_once(self, *, apply=True):
        return run_cleanup(
            self.rules,
            client=self.client,
            policy=self.policy,
            ledger=self.ledger,
            actor="synthetic-operator",
            apply=apply,
            reviewed_digest=plan_digest(self.rules, self.policy),
        )

    def test_repeated_capped_runs_label_every_match_once_newest_first_then_do_nothing(self) -> None:
        for expected in self.order:
            out = self.run_once()
            self.assertEqual(out["gmail"]["rules"][0]["matched"], 1)
            self.assertEqual(self.fake.modifications[-1], ([expected], ["Label_3"], []))
        self.assertEqual(len(self.fake.modifications), 4)
        self.assertTrue(all("Label_3" in labels for labels in self.fake.labels.values()))
        final = self.run_once()
        self.assertEqual(final["gmail"]["rules"][0]["matched"], 0)
        self.assertEqual(final["actions"], [])
        self.assertEqual(len(self.fake.modifications), 4)

    def test_dry_run_reports_the_cap_without_labeling_and_stays_on_the_newest_match(self) -> None:
        for _ in range(2):
            rule = self.run_once(apply=False)["gmail"]["rules"][0]
            self.assertEqual((rule["matched"], rule["capped"]), (1, True))
        self.assertEqual(self.fake.modifications, [])

    def test_protected_mail_is_skipped_and_never_labeled_across_runs(self) -> None:
        self.fake.labels["m2"].add("Label_1")  # user-protected, even if a search returns it
        by_order = _label_aware_search(self.fake, self.order)
        # a search that honors only the destination-label exclusion and leaks protected mail
        self.fake.matches = lambda q: by_order(" ".join(t for t in q.split() if t == "-label:Cleaned"))
        for _ in range(5):
            self.run_once()
        labeled = [i for ids, _, _ in self.fake.modifications for i in ids]
        self.assertEqual(sorted(labeled), ["m1", "m3", "m4"])
