"""Shared dry-run (default) vs apply wrapper.

Every connector builds `PlannedAction`s and hands them, with an executor, to `run_gate`. The gate checks scope for
the whole batch first, plans without side effects unless `apply` is set, and audits each applied mutation.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from scribe.constants import (
    CONNECTORS,
    MODE_APPLY,
    MODE_DRY_RUN,
    PLAN_SCHEMA,
    STATUS_APPLIED,
    STATUS_FAILED,
    STATUS_PLANNED,
    STATUS_REFUSED,
    STATUS_SKIPPED,
)
from scribe.errors import GateError, LedgerError, PolicyRefusal
from scribe.ledger import Ledger, validate_identifiers, validate_metadata
from scribe.policy import Policy


@dataclass(frozen=True)
class PlannedAction:
    """One intended mutation. `preview` is operator-facing; it is validated like ledger metadata."""

    connector: str
    operation: str
    target_id: str
    preview: dict[str, Any]
    scope: tuple[str, ...] = ()  # policy targets (project, space, recipients, labels); defaults to (target_id,)
    before: dict[str, Any] | None = None


@dataclass(frozen=True)
class ActionOutcome:
    after: dict[str, Any] | None = None
    undo: dict[str, Any] | None = None


Executor = Callable[[PlannedAction], ActionOutcome]


@dataclass
class ActionResult:
    action: PlannedAction
    status: str
    reason: str | None = None
    action_id: str | None = None
    outcome: dict[str, Any] | None = None  # audited `after` metadata of an applied action (new IDs, deduplicated)

    def to_dict(self) -> dict[str, Any]:
        return {
            "connector": self.action.connector,
            "operation": self.action.operation,
            "target_id": self.action.target_id,
            "status": self.status,
            "preview": self.action.preview,
            "reason": self.reason,
            "action_id": self.action_id,
            "outcome": self.outcome,
        }


@dataclass
class GateReport:
    mode: str
    batch_id: str
    actions: list[ActionResult] = field(default_factory=list)

    @property
    def refused(self) -> bool:
        return any(result.status == STATUS_REFUSED for result in self.actions)

    @property
    def ok(self) -> bool:
        return not any(result.status in {STATUS_REFUSED, STATUS_FAILED} for result in self.actions)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": PLAN_SCHEMA,
            "mode": self.mode,
            "batch_id": self.batch_id,
            "ok": self.ok,
            "counts": dict(Counter(result.status for result in self.actions)),
            "actions": [result.to_dict() for result in self.actions],
        }


def _http_status(exc: BaseException) -> int | None:
    """The upstream HTTP status carried by a connector error, if any. Never the message or response body."""
    status = getattr(exc, "status", None)
    if isinstance(status, int) and not isinstance(status, bool) and 100 <= status <= 599:
        return status
    return None


def _validate_plan(actions: Sequence[PlannedAction], actor: str) -> None:
    if not actions:
        raise GateError("Nothing to do: the plan has no actions")
    for action in actions:
        if action.connector not in CONNECTORS:
            raise GateError(f"Unknown connector: {action.connector!r}")
        validate_identifiers(actor=actor, operation=action.operation, target_id=action.target_id)
        validate_metadata(action.preview, "preview")
        validate_metadata(action.before, "before")


def run_gate(
    actions: Sequence[PlannedAction],
    *,
    apply: bool,
    policy: Policy,
    ledger: Ledger,
    executor: Executor,
    actor: str,
) -> GateReport:
    """Plan (default) or apply a batch. Out-of-scope targets refuse the entire batch before any execution."""
    _validate_plan(actions, actor)
    report = GateReport(mode=MODE_APPLY if apply else MODE_DRY_RUN, batch_id=uuid.uuid4().hex)

    refusals: dict[int, str] = {}
    for index, action in enumerate(actions):
        try:
            policy.check(action.connector, action.scope or (action.target_id,))
        except PolicyRefusal as exc:
            refusals[index] = str(exc)
    if refusals:
        for index, action in enumerate(actions):
            reason = refusals.get(index)
            if reason:
                report.actions.append(ActionResult(action, STATUS_REFUSED, reason))
            else:
                report.actions.append(ActionResult(action, STATUS_SKIPPED, "batch refused"))
        return report

    if not apply:
        report.actions.extend(ActionResult(action, STATUS_PLANNED) for action in actions)
        return report

    ledger.preflight()
    halted = False
    for action in actions:
        if halted:
            report.actions.append(ActionResult(action, STATUS_SKIPPED, "earlier action failed"))
            continue
        common = {
            "actor": actor,
            "profile": policy.profile.name,
            "connector": action.connector,
            "operation": action.operation,
            "target_id": action.target_id,
            "batch_id": report.batch_id,
            "before": action.before,
        }
        try:
            outcome = executor(action)
        except Exception as exc:  # the type is audited; the message may carry upstream content and is dropped
            record = ledger.append(**common, status=STATUS_FAILED, error={"type": type(exc).__name__})
            reason = type(exc).__name__
            http_status = _http_status(exc)
            if http_status is not None:
                reason = f"{reason} (HTTP {http_status})"  # shown in the output only; the ledger schema is unchanged
            report.actions.append(ActionResult(action, STATUS_FAILED, reason, record["action_id"]))
            halted = True
            continue
        shown = outcome.after
        try:
            record = ledger.append(**common, status=STATUS_APPLIED, after=outcome.after, undo=outcome.undo)
        except LedgerError:
            shown = None
            # The mutation already happened: never leave it unaudited because its metadata was unacceptable.
            record = ledger.append(**common, status=STATUS_APPLIED, error={"type": "UnrecordedOutcomeMetadata"})
        report.actions.append(ActionResult(action, STATUS_APPLIED, None, record["action_id"], shown))
    return report
