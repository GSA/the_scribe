from __future__ import annotations

from support import TempDirTestCase, profiles_payload

from scribe.errors import GateError, LedgerError
from scribe.gate import ActionOutcome, PlannedAction, run_gate
from scribe.ledger import Ledger
from scribe.policy import Policy
from scribe.profiles import parse_profiles


def _action(target: str = "DEMO-1", **kw) -> PlannedAction:
    return PlannedAction(connector="jira", operation="comment.create", target_id=target, preview={"n": 1}, **kw)


class GateTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.policy = Policy(parse_profiles(profiles_payload()).select("synthetic"))
        self.ledger = Ledger(self.base / "state" / "actions.jsonl")
        self.calls: list[str] = []

    def executor(self, action: PlannedAction) -> ActionOutcome:
        self.calls.append(action.target_id)
        return ActionOutcome(after={"ok": True}, undo={"delete": action.target_id})

    def run_gate(self, actions, *, apply: bool, executor=None):
        return run_gate(
            actions,
            apply=apply,
            policy=self.policy,
            ledger=self.ledger,
            executor=executor or self.executor,
            actor="synthetic-operator",
        )

    def test_dry_run_is_default_plans_and_touches_nothing(self) -> None:
        report = self.run_gate([_action("DEMO-1"), _action("DEMO-2")], apply=False)
        self.assertEqual(report.mode, "dry-run")
        self.assertEqual([a.status for a in report.actions], ["planned", "planned"])
        self.assertEqual(self.calls, [])
        self.assertFalse(self.ledger.path.exists())
        self.assertEqual(report.to_dict()["schema"], "scribe.plan/v1")
        self.assertEqual(report.to_dict()["counts"], {"planned": 2})

    def test_apply_executes_in_order_and_audits_each_mutation(self) -> None:
        report = self.run_gate([_action("DEMO-1"), _action("SAMPLE-2")], apply=True)
        self.assertTrue(report.ok)
        self.assertEqual(self.calls, ["DEMO-1", "SAMPLE-2"])
        records = self.ledger.read()
        self.assertEqual([r["status"] for r in records], ["applied", "applied"])
        self.assertEqual(records[0]["undo"], {"delete": "DEMO-1"})
        self.assertEqual(len({r["batch_id"] for r in records}), 1)
        self.assertEqual(records[0]["actor"], "synthetic-operator")

    def test_out_of_scope_target_refuses_the_whole_batch_before_any_work(self) -> None:
        report = self.run_gate([_action("DEMO-1"), _action("OTHER-9")], apply=True)
        self.assertFalse(report.ok)
        self.assertTrue(report.refused)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.ledger.path.exists())
        refused = self.run_gate([_action("OTHER-9")], apply=False)
        self.assertTrue(refused.refused)

    def test_failure_is_audited_without_message_and_stops_the_batch(self) -> None:
        def boom(action: PlannedAction) -> ActionOutcome:
            self.calls.append(action.target_id)
            if action.target_id == "DEMO-2":
                raise RuntimeError("upstream said: confidential text")
            return ActionOutcome(after={"ok": True})

        report = self.run_gate([_action("DEMO-1"), _action("DEMO-2"), _action("DEMO-3")], apply=True, executor=boom)
        self.assertFalse(report.ok)
        self.assertEqual(self.calls, ["DEMO-1", "DEMO-2"])
        self.assertEqual([a.status for a in report.actions], ["applied", "failed", "skipped"])
        records = self.ledger.read()
        self.assertEqual([r["status"] for r in records], ["applied", "failed"])
        self.assertEqual(records[1]["error"], {"type": "RuntimeError"})
        self.assertNotIn("confidential", self.ledger.path.read_text())

    def test_unwritable_ledger_blocks_apply_before_the_first_mutation(self) -> None:
        self.ledger.path.parent.mkdir(parents=True)
        self.ledger.path.mkdir()
        with self.assertRaises(LedgerError):
            self.run_gate([_action("DEMO-1")], apply=True)
        self.assertEqual(self.calls, [])

    def test_empty_plan_and_unknown_connector_are_invalid(self) -> None:
        with self.assertRaises(GateError):
            self.run_gate([], apply=False)
        with self.assertRaises(GateError):
            self.run_gate([PlannedAction(connector="fax", operation="x", target_id="1", preview={})], apply=False)

    def test_invalid_ledger_identifiers_block_every_mutation(self) -> None:
        for actions, actor in (
            ([PlannedAction("jira", "", "DEMO-1", {})], "synthetic-operator"),
            ([_action("DEMO-1"), PlannedAction("jira", "x" * 600, "DEMO-2", {})], "synthetic-operator"),
            ([_action("DEMO-1")], ""),
        ):
            with self.subTest(actor=actor), self.assertRaises(LedgerError):
                run_gate(
                    actions, apply=True, policy=self.policy, ledger=self.ledger, executor=self.executor, actor=actor
                )
        self.assertEqual(self.calls, [])
