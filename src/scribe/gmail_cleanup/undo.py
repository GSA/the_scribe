"""Undo a cleanup run: restore the label deltas recorded in the `scribe.action/v1` ledger."""

from __future__ import annotations

from scribe.constants import GMAIL_CONNECTOR, STATUS_APPLIED
from scribe.errors import ConfigError
from scribe.gate import ActionOutcome, GateReport, PlannedAction, run_gate
from scribe.gmail_cleanup.client import CleanupGmail
from scribe.gmail_cleanup.engine import protected_label_ids
from scribe.ledger import Ledger
from scribe.policy import Policy

UNDO_OPERATION = "message.undo"
_CLEANUP_PREFIX = "message."


def _undone_ids(records: list[dict]) -> set[str]:
    return {
        (record.get("before") or {}).get("undoes_action_id")
        for record in records
        if record["connector"] == GMAIL_CONNECTOR
        and record["operation"] == UNDO_OPERATION
        and record["status"] == STATUS_APPLIED
    }


def run_undo(
    run_id: str, *, client: CleanupGmail, policy: Policy, ledger: Ledger, actor: str, apply: bool
) -> GateReport:
    """Dry-run by default. Each ledger record of the run is restored once; a repeated undo finds nothing to do."""
    records = ledger.read()
    originals = [
        record
        for record in records
        if record["connector"] == GMAIL_CONNECTOR
        and record["batch_id"] == run_id
        and record["status"] == STATUS_APPLIED
        and record["operation"] != UNDO_OPERATION
        and record["operation"].startswith(_CLEANUP_PREFIX)
    ]
    if not originals:
        raise ConfigError(f"No applied Gmail cleanup actions found for run {run_id!r}")
    done = _undone_ids(records)
    pending = [record for record in originals if record["action_id"] not in done and record.get("undo")]
    report = GateReport(mode="apply" if apply else "dry-run", batch_id="")
    if not pending:
        return report
    labels = client.list_labels()
    names = {label.id: label.name for label in labels}
    protected = protected_label_ids(labels, policy)
    payloads: dict[str, dict] = {}
    actions: list[PlannedAction] = []
    for record in reversed(pending):  # newest first
        undo = record["undo"]
        payloads[record["action_id"]] = undo
        scope = tuple(names.get(i, i) for i in (*undo["add_label_ids"], *undo["remove_label_ids"]))
        actions.append(
            PlannedAction(
                connector=GMAIL_CONNECTOR,
                operation=UNDO_OPERATION,
                target_id=record["action_id"],
                preview={
                    "run_id": run_id,
                    "message_count": len(undo["message_ids"]),
                    "skipped_protected": sum(  # starred or protected since the run: undo leaves these alone
                        bool(protected & m.label_ids) for m in client.get_messages(undo["message_ids"])
                    ),
                },
                scope=scope,
                before={"undoes_action_id": record["action_id"], "run_id": run_id},
            )
        )

    def execute(action: PlannedAction) -> ActionOutcome:
        undo = payloads[action.target_id]
        current = client.get_messages(undo["message_ids"])  # mail deleted since the run is absent
        # Starred or protected-labelled since the cleanup: leave it as the owner now has it.
        safe = [m.id for m in current if not protected & m.label_ids]
        if safe:
            client.batch_modify(safe, add_label_ids=undo["add_label_ids"], remove_label_ids=undo["remove_label_ids"])
        return ActionOutcome(
            after={
                "restored": len(safe),
                "missing": len(undo["message_ids"]) - len(current),
                "skipped_protected": len(current) - len(safe),
            }
        )

    return run_gate(actions, apply=apply, policy=policy, ledger=ledger, executor=execute, actor=actor)
