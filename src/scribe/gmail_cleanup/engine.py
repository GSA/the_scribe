"""Plan and run Gmail cleanup rules through the shared gate.

Guards, in order: rule queries must be specific (see `rules.validate_query`); every label a rule touches is checked
against the profile's protected labels before any Gmail call; searches exclude protected mail; each candidate is
re-checked against its real label IDs (built-in plus profile-protected labels always win); a later rule never touches
a message an earlier rule claimed; and the executor re-checks each batch immediately before modifying it.
Only counts, label IDs and message IDs are recorded: never subjects, snippets or bodies.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from scribe.constants import GMAIL_BUILTIN_PROTECTED, GMAIL_CONNECTOR, GMAIL_UNDO_CHUNK, MODE_DRY_RUN
from scribe.errors import ConfigError, PolicyRefusal
from scribe.gate import ActionOutcome, GateReport, PlannedAction, run_gate
from scribe.gmail_cleanup.client import CleanupGmail, GmailLabel, MessageInfo
from scribe.gmail_cleanup.rules import Rule, rules_digest
from scribe.ledger import Ledger
from scribe.policy import Policy

INBOX, UNREAD, TRASH = "INBOX", "UNREAD", "TRASH"
UNKNOWN_DOMAIN = "unknown"
MAX_DOMAINS_REPORTED = 25
OTHER_DOMAINS = "other"
FETCH_FACTOR = 2  # fetch up to this many times max_batch so protected or finished mail does not starve a rule
_PLAIN_LABEL_RE = re.compile(r"[A-Za-z0-9._-]+")

# action -> (label IDs added, label IDs removed); `label` adds the rule's own label.
_DELTAS = {"archive": ((), (INBOX,)), "mark-read": ((), (UNREAD,)), "trash": ((TRASH,), ()), "label": ((), ())}
_SEARCH_SCOPE = {"archive": "in:inbox", "mark-read": "is:unread", "trash": "-in:trash", "label": ""}


@dataclass(frozen=True)
class Delta:
    add: tuple[str, ...]
    remove: tuple[str, ...]


@dataclass
class GmailPlan:
    actions: list[PlannedAction] = field(default_factory=list)
    payloads: dict[str, tuple[Delta, tuple[str, ...]]] = field(default_factory=dict)  # target_id -> delta, ids
    rules: list[dict[str, Any]] = field(default_factory=list)
    digest: str = ""
    protected_ids: frozenset[str] = frozenset()


def touched_label_names(rule: Rule) -> list[str]:
    """Label names the rule changes, for the protected-label check (system labels use their canonical names)."""
    if rule.action == "label":
        return [rule.label or ""]
    add, remove = _DELTAS[rule.action]
    return [*add, *remove]


def plan_digest(rules: Sequence[Rule], policy: Policy) -> str:
    return rules_digest(rules, policy.profile.gmail_protected_labels)


def _label_term(name: str) -> str:
    cleaned = name.replace('"', "")
    return cleaned if _PLAIN_LABEL_RE.fullmatch(cleaned) else f'"{cleaned}"'


def effective_query(rule: Rule, protected_names: Sequence[str]) -> str:
    parts = [rule.query, f"older_than:{rule.min_age_days}d"]
    if _SEARCH_SCOPE[rule.action]:
        parts.append(_SEARCH_SCOPE[rule.action])
    if rule.action == "label" and rule.label:  # finished mail must not crowd out the rest of a capped run
        parts.append(f"-label:{_label_term(rule.label)}")
    parts += ["-is:starred", "-is:important"]
    parts += [f"-label:{_label_term(name)}" for name in sorted(protected_names) if name]
    return " ".join(parts)


def _label_index(labels: Sequence[GmailLabel]) -> dict[str, str]:
    return {label.name.casefold(): label.id for label in labels}


def protected_label_ids(labels: Sequence[GmailLabel], policy: Policy) -> frozenset[str]:
    wanted = GMAIL_BUILTIN_PROTECTED | policy.profile.gmail_protected_labels
    ids = {label.id for label in labels if label.name.casefold() in wanted or label.id.casefold() in wanted}
    return frozenset(ids | {name.upper() for name in GMAIL_BUILTIN_PROTECTED})


def _delta_for(rule: Rule, index: dict[str, str]) -> Delta:
    add, remove = _DELTAS[rule.action]
    if rule.action == "label":
        label_id = index.get((rule.label or "").casefold())
        if label_id is None:
            raise ConfigError(f"Rule {rule.name!r}: Gmail label {rule.label!r} does not exist (labels are not created)")
        add = (label_id,)
    return Delta(tuple(add), tuple(remove))


def _already_done(delta: Delta, info: MessageInfo) -> bool:
    return all(i in info.label_ids for i in delta.add) and not any(i in info.label_ids for i in delta.remove)


def _summarize(domains: Counter[str]) -> dict[str, int]:
    ranked = domains.most_common()
    shown = dict(ranked[:MAX_DOMAINS_REPORTED])
    rest = sum(count for _, count in ranked[MAX_DOMAINS_REPORTED:])
    if rest:
        shown[OTHER_DOMAINS] = rest
    return shown


def build_plan(rules: Sequence[Rule], *, client: CleanupGmail, policy: Policy) -> GmailPlan:
    """Read-only: check scope, search, filter and group matches into gate actions. No label changes happen here."""
    for rule in rules:  # fail closed before any network call
        names = touched_label_names(rule)
        policy.check_gmail_labels(names)
        builtin = sorted(name for name in names if name.casefold() in GMAIL_BUILTIN_PROTECTED)
        if builtin:
            raise PolicyRefusal(f"Rule {rule.name!r} would change built-in protected label(s) {builtin}")
    labels = client.list_labels()
    index = _label_index(labels)
    protected = protected_label_ids(labels, policy)
    by_folded = {label.name.casefold(): label.name for label in labels}  # search with the label's real spelling
    protected_names = sorted(by_folded.get(name, name) for name in policy.profile.gmail_protected_labels)
    plan = GmailPlan(digest=plan_digest(rules, policy), protected_ids=protected)
    claimed: set[str] = set()
    for rule in rules:
        delta = _delta_for(rule, index)
        query = effective_query(rule, protected_names)
        ids = list(dict.fromkeys(client.search_message_ids(query, rule.max_batch * FETCH_FACTOR + 1)))
        infos = {info.id: info for info in client.get_messages(ids)}
        stats = {"excluded_protected": 0, "already_done": 0, "claimed_by_earlier": 0}
        eligible: list[MessageInfo] = []
        for message_id in ids:
            info = infos.get(message_id)
            if info is None:
                continue
            if protected & info.label_ids:
                stats["excluded_protected"] += 1
            elif message_id in claimed:
                stats["claimed_by_earlier"] += 1
            elif _already_done(delta, info):
                stats["already_done"] += 1
            else:
                eligible.append(info)
        chosen = eligible[: rule.max_batch]
        claimed.update(info.id for info in chosen)
        domains = Counter(info.sender_domain or UNKNOWN_DOMAIN for info in chosen)
        plan.rules.append(
            {
                "name": rule.name,
                "action": rule.action,
                "matched": len(chosen),
                "capped": len(eligible) > rule.max_batch,
                "by_sender_domain": _summarize(domains),
                **stats,
            }
        )
        scope = tuple(touched_label_names(rule))
        for number, start in enumerate(range(0, len(chosen), GMAIL_UNDO_CHUNK), start=1):
            group = chosen[start : start + GMAIL_UNDO_CHUNK]
            target = f"{rule.name}:{number}"
            plan.payloads[target] = (delta, tuple(info.id for info in group))
            plan.actions.append(
                PlannedAction(
                    connector=GMAIL_CONNECTOR,
                    operation=f"message.{rule.action}",
                    target_id=target,
                    preview={"rule": rule.name, "message_count": len(group)},
                    scope=scope,
                    before={"message_count": len(group)},
                )
            )
    return plan


def _reverse(delta: Delta) -> Delta:
    return Delta(add=delta.remove, remove=delta.add)


def make_executor(plan: GmailPlan, client: CleanupGmail):
    """Executor for the gate: re-check each batch right before modifying it, then record exactly what changed."""

    def execute(action: PlannedAction) -> ActionOutcome:
        delta, ids = plan.payloads[action.target_id]
        current = client.get_messages(ids)
        safe = [m.id for m in current if not plan.protected_ids & m.label_ids and not _already_done(delta, m)]
        if safe:
            client.batch_modify(safe, add_label_ids=delta.add, remove_label_ids=delta.remove)
        back = _reverse(delta)
        return ActionOutcome(
            after={"modified": len(safe), "skipped": len(ids) - len(safe)},
            undo={"message_ids": safe, "add_label_ids": list(back.add), "remove_label_ids": list(back.remove)}
            if safe
            else None,
        )

    return execute


def run_cleanup(
    rules: Sequence[Rule],
    *,
    client: CleanupGmail,
    policy: Policy,
    ledger: Ledger,
    actor: str,
    apply: bool,
    reviewed_digest: str | None = None,
) -> dict[str, Any]:
    """Dry-run by default. Applying requires the `rules_digest` printed by a dry run of the same rules."""
    if apply and reviewed_digest != plan_digest(rules, policy):
        raise ConfigError("Apply needs --rules-digest from a dry run of these exact rules and protected labels")
    plan = build_plan(rules, client=client, policy=policy)
    if plan.actions:
        report = run_gate(
            plan.actions,
            apply=apply,
            policy=policy,
            ledger=ledger,
            executor=make_executor(plan, client),
            actor=actor,
        )
        out = report.to_dict()
    else:
        out = GateReport(mode="apply" if apply else MODE_DRY_RUN, batch_id="").to_dict()
        out["batch_id"] = None
    out["gmail"] = {"rules_digest": plan.digest, "rules": plan.rules}
    return out
