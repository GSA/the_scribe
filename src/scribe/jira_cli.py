"""`scribe jira ...` subcommands: comment, create, update, transition and attach.

Each command plans offline (dry-run needs no credentials or network) and runs through `run_gate`. Credentials are
loaded only for `--apply`, after the scope check has passed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping
from typing import Any

from scribe.config import actor_name, jira_credentials_path, ledger_path, profiles_path
from scribe.constants import ENV_PROFILE, EXIT_ERROR, EXIT_OK, EXIT_REFUSED, JIRA_TEXT_MAX_CHARS
from scribe.errors import PolicyRefusal
from scribe.gate import GateReport, PlannedAction, run_gate
from scribe.jira_client import JiraClient
from scribe.jira_credentials import load_jira_credentials
from scribe.jira_writer import (
    JiraExecutor,
    load_extra_fields,
    plan_attach,
    plan_comment,
    plan_create,
    plan_transition,
    plan_update,
    read_text_input,
)
from scribe.ledger import Ledger
from scribe.policy import Policy
from scribe.profiles import load_profiles

JIRA_COMMAND = "jira"


def _text_options(parser: argparse.ArgumentParser, name: str, *, required: bool = False) -> None:
    group = parser.add_mutually_exclusive_group(required=required)
    group.add_argument(f"--{name}", help=f"{name} text (up to {JIRA_TEXT_MAX_CHARS} characters)")
    group.add_argument(f"--{name}-file", help=f"read the {name} from a file (- for stdin)")


def register(sub: Any, add_gate_arguments: Callable[[argparse.ArgumentParser], None]) -> None:
    """Add the `jira` command group to the top-level subparsers."""
    jira = sub.add_parser(JIRA_COMMAND, help="Jira writer (dry-run by default; --apply to execute)")
    jira.add_argument("--profiles", help="profiles file (default: SCRIBE_PROFILES_CONFIG or the config directory)")
    jira.add_argument("--profile", help="profile name (default: SCRIBE_PROFILE or the manifest default)")
    jira.add_argument("--credentials", help="Jira write credentials file (default: SCRIBE_JIRA_CREDENTIALS)")
    commands = jira.add_subparsers(dest="jira_command", required=True)

    def command(name: str, help_text: str, handler: Callable[..., list[PlannedAction]]) -> argparse.ArgumentParser:
        parser = commands.add_parser(name, help=help_text)
        add_gate_arguments(parser)
        parser.set_defaults(plan=handler)
        return parser

    comment = command("comment", "add a comment to an issue", _plan_comment)
    comment.add_argument("issue", help="issue key, for example DEMO-1")
    _text_options(comment, "body", required=True)
    comment.add_argument("--idempotency-key", help="stable key; a retry with the same key never double-posts")
    comment.add_argument("--allow-duplicate", action="store_true", help="skip the identical-comment check")

    create = command("create", "create an issue", _plan_create)
    create.add_argument("--project", required=True, help="project key, for example DEMO")
    create.add_argument("--type", dest="issue_type", required=True, help="issue type name, for example Task")
    create.add_argument("--summary", required=True)
    _text_options(create, "description")
    create.add_argument("--label", action="append", dest="labels", help="label (repeatable)")
    create.add_argument("--fields-file", help="JSON object of additional fields (custom fields)")
    create.add_argument("--idempotency-key", help="stable key; a retry with the same key never creates twice")

    update = command("update", "update issue fields", _plan_update)
    update.add_argument("issue")
    update.add_argument("--summary")
    _text_options(update, "description")
    update.add_argument("--add-label", action="append", dest="add_labels")
    update.add_argument("--remove-label", action="append", dest="remove_labels")
    update.add_argument("--fields-file", help="JSON object of additional fields (custom fields)")

    transition = command("transition", "move an issue through a workflow transition", _plan_transition)
    transition.add_argument("issue")
    transition.add_argument("--to", required=True, help="transition id, transition name or target status name")
    transition.add_argument("--fields-file", help="JSON object of fields required by the transition")

    attach = command("attach", "attach a local file to an issue", _plan_attach)
    attach.add_argument("issue")
    attach.add_argument("file", help="regular file to upload")
    attach.add_argument("--name", help="attachment name (default: the file name)")


def _stdin_reader(limit: int) -> bytes:
    return sys.stdin.buffer.read(limit)


def _text(args: argparse.Namespace, name: str) -> str | None:
    return read_text_input(
        getattr(args, name), getattr(args, f"{name}_file"), name.capitalize(), stdin_reader=_stdin_reader
    )


def _plan_comment(args: argparse.Namespace) -> list[PlannedAction]:
    return [
        plan_comment(
            args.issue,
            _text(args, "body"),
            idempotency_key=args.idempotency_key,
            allow_duplicate=args.allow_duplicate,
        )
    ]


def _plan_create(args: argparse.Namespace) -> list[PlannedAction]:
    return [
        plan_create(
            args.project,
            args.issue_type,
            args.summary,
            description=_text(args, "description"),
            labels=args.labels,
            extra_fields=load_extra_fields(args.fields_file),
            idempotency_key=args.idempotency_key,
        )
    ]


def _plan_update(args: argparse.Namespace) -> list[PlannedAction]:
    return [
        plan_update(
            args.issue,
            summary=args.summary,
            description=_text(args, "description"),
            add_labels=args.add_labels,
            remove_labels=args.remove_labels,
            extra_fields=load_extra_fields(args.fields_file),
        )
    ]


def _plan_transition(args: argparse.Namespace) -> list[PlannedAction]:
    return [plan_transition(args.issue, args.to, extra_fields=load_extra_fields(args.fields_file))]


def _plan_attach(args: argparse.Namespace) -> list[PlannedAction]:
    return [plan_attach(args.issue, args.file, name=args.name)]


def make_client(args: argparse.Namespace, environ: Mapping[str, str]) -> JiraClient:
    """Build the live client from the Jira write credentials file. Tests replace this with a fake."""
    return JiraClient(load_jira_credentials(jira_credentials_path(args.credentials, environ)))


def _emit(report: GateReport) -> None:
    print(json.dumps(report.to_dict(), indent=2, sort_keys=True))


def run_jira(args: argparse.Namespace, environ: Mapping[str, str] | None) -> int:
    env = os.environ if environ is None else environ
    apply = bool(getattr(args, "apply", False))
    actions = args.plan(args)
    manifest = load_profiles(profiles_path(args.profiles, env))
    policy = Policy(manifest.select(args.profile or env.get(ENV_PROFILE, "").strip() or None))
    executor = _dry_run_only
    if apply and _in_scope(policy, actions):
        executor = JiraExecutor(make_client(args, env))  # credentials are read only once scope has passed
    report = run_gate(
        actions,
        apply=apply,
        policy=policy,
        ledger=Ledger(ledger_path(env)),
        executor=executor,
        actor=actor_name(env),
    )
    _emit(report)
    if report.refused:
        return EXIT_REFUSED
    return EXIT_OK if report.ok else EXIT_ERROR


def _in_scope(policy: Policy, actions: list[PlannedAction]) -> bool:
    try:
        for action in actions:
            policy.check(action.connector, action.scope or (action.target_id,))
    except PolicyRefusal:
        return False
    return True


def _dry_run_only(action: PlannedAction):  # pragma: no cover - the gate never calls it without --apply
    raise AssertionError("executor called during a dry run")
