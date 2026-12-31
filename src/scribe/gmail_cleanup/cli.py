"""`scribe gmail cleanup` and `scribe gmail undo`: argument wiring for the cleanup engine."""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable, Mapping
from typing import Any

from scribe.config import actor_name, gmail_rules_path, ledger_path, profiles_path
from scribe.constants import ENV_PROFILE, EXIT_ERROR, EXIT_OK, EXIT_REFUSED
from scribe.errors import ConfigError, PolicyRefusal
from scribe.gmail_cleanup.client import GmailClient
from scribe.gmail_cleanup.engine import run_cleanup
from scribe.gmail_cleanup.rules import load_rules
from scribe.gmail_cleanup.undo import run_undo
from scribe.ledger import Ledger
from scribe.policy import Policy
from scribe.profiles import load_profiles

ClientFactory = Callable[[Mapping[str, str]], GmailClient]


def default_client_factory(environ: Mapping[str, str]) -> GmailClient:
    """Build the live Gmail client. It comes from the shared write-OAuth module owned by the_scribe#11c1."""
    raise ConfigError(
        "The shared Gmail write client (the_scribe#11c1) is not installed in this build; "
        "cleanup rules, guards and undo are implemented against the GmailClient interface only"
    )


# Tests (and the 11c1 wiring) replace this single seam.
client_factory: ClientFactory = default_client_factory


def add_parser(
    sub: Any, add_profile_arguments: Callable[[argparse.ArgumentParser], None], add_gate_arguments: Any
) -> None:
    gmail = sub.add_parser("gmail", help="Gmail cleanup: rule-based archive/label/mark-read/trash with undo")
    commands = gmail.add_subparsers(dest="gmail_command", required=True)

    cleanup = commands.add_parser("cleanup", help="plan (default) or apply cleanup rules")
    add_profile_arguments(cleanup)
    cleanup.add_argument("--rules", help="rules file (default: SCRIBE_GMAIL_RULES or the config directory)")
    add_gate_arguments(cleanup)
    cleanup.add_argument("--rules-digest", help="digest printed by a dry run of these rules; required with --apply")

    undo = commands.add_parser("undo", help="restore the label changes of a cleanup run (dry-run by default)")
    add_profile_arguments(undo)
    undo.add_argument("run_id", help="batch_id printed by the cleanup run")
    add_gate_arguments(undo)


def _policy(args: argparse.Namespace, env: Mapping[str, str]) -> Policy:
    manifest = load_profiles(profiles_path(args.profiles, env))
    return Policy(manifest.select(args.profile or env.get(ENV_PROFILE, "").strip() or None))


def dispatch(
    args: argparse.Namespace, environ: Mapping[str, str] | None, emit: Callable[[Mapping[str, Any]], None]
) -> int:
    env = os.environ if environ is None else environ
    policy = _policy(args, env)
    ledger = Ledger(ledger_path(env))
    apply = bool(args.apply)
    try:
        if args.gmail_command == "cleanup":
            rules = load_rules(gmail_rules_path(args.rules, env))
            payload = run_cleanup(
                rules,
                client=client_factory(env),
                policy=policy,
                ledger=ledger,
                actor=actor_name(env),
                apply=apply,
                reviewed_digest=args.rules_digest,
            )
            emit(payload)
            return EXIT_OK if payload["ok"] else EXIT_ERROR
        report = run_undo(
            args.run_id, client=client_factory(env), policy=policy, ledger=ledger, actor=actor_name(env), apply=apply
        )
        payload = report.to_dict()
        emit(payload)
        return EXIT_OK if payload["ok"] else EXIT_ERROR
    except PolicyRefusal as exc:
        emit({"allowed": False, "connector": "gmail", "reason": str(exc)})
        return EXIT_REFUSED
