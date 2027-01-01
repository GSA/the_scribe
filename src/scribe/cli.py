"""Command line entry point: shared dry-run/apply flags and the foundation commands.

Writer connectors register their subcommands with `add_gate_arguments` so every mutation defaults to a dry run.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from typing import Any

from scribe.auth_cli import register as register_auth
from scribe.auth_cli import run_auth
from scribe.config import actor_name, ledger_path, profiles_path
from scribe.constants import (
    APP_SLUG,
    APP_VERSION,
    AUTH_COMMAND,
    CONNECTORS,
    ENV_PROFILE,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_REFUSED,
    MODE_APPLY,
    MODE_DRY_RUN,
)
from scribe.email_command import register_email, run_email
from scribe.errors import PolicyRefusal, ScribeError
from scribe.gmail_cleanup import cli as gmail_cli
from scribe.jira_cli import JIRA_COMMAND, run_jira
from scribe.jira_cli import register as register_jira
from scribe.ledger import Ledger
from scribe.policy import Policy
from scribe.profiles import load_profiles


def add_gate_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the shared `--dry-run` (default) / `--apply` pair to a mutating subcommand."""
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", help="plan and print a preview only (default)")
    group.add_argument("--apply", action="store_true", help="execute the plan and audit each mutation")


def mode_from_args(args: argparse.Namespace) -> str:
    return MODE_APPLY if getattr(args, "apply", False) else MODE_DRY_RUN


def _add_profile_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--profiles", help="profiles file (default: SCRIBE_PROFILES_CONFIG or the config directory)")
    parser.add_argument("--profile", help="profile name (default: SCRIBE_PROFILE or the manifest default)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=APP_SLUG, description="Safe, dry-run-first write-side gateway.")
    parser.add_argument("--version", action="version", version=f"{APP_SLUG} {APP_VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)

    profiles = sub.add_parser("profiles", help="inspect profile configuration")
    profiles_sub = profiles.add_subparsers(dest="profiles_command", required=True)
    validate = profiles_sub.add_parser("validate", help="validate the profiles file")
    validate.add_argument("--profiles", help="profiles file to validate")

    check = sub.add_parser("check", help="check targets against a profile allowlist (exit 3 when refused)")
    _add_profile_arguments(check)
    check.add_argument("connector", choices=CONNECTORS)
    check.add_argument("targets", nargs="+", help="issue/project keys, space keys, addresses or labels")

    ledger = sub.add_parser("ledger", help="inspect the audit ledger")
    ledger_sub = ledger.add_subparsers(dest="ledger_command", required=True)
    show = ledger_sub.add_parser("show", help="print recent ledger records")
    show.add_argument("--limit", type=int, default=20, help="newest records to print (default 20)")
    gmail_cli.add_parser(sub, _add_profile_arguments, add_gate_arguments)

    from scribe.confluence import cli as confluence_cli  # deferred: the connector imports this module

    confluence_cli.register(sub)
    register_jira(sub, add_gate_arguments)
    register_email(sub)
    register_auth(sub)
    return parser


def _emit(payload: Mapping[str, Any]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True))


def _command_profiles_validate(args: argparse.Namespace, environ: Mapping[str, str] | None) -> int:
    manifest = load_profiles(profiles_path(args.profiles, environ))
    _emit({"ok": True, "profiles": sorted(manifest.profiles), "default_profile": manifest.default_profile})
    return EXIT_OK


def _command_check(args: argparse.Namespace, environ: Mapping[str, str] | None) -> int:
    env = os.environ if environ is None else environ
    manifest = load_profiles(profiles_path(args.profiles, env))
    name = args.profile or env.get(ENV_PROFILE, "").strip() or None
    policy = Policy(manifest.select(name))
    try:
        policy.check(args.connector, args.targets)
    except PolicyRefusal as exc:
        _emit({"allowed": False, "connector": args.connector, "reason": str(exc)})
        return EXIT_REFUSED
    _emit({"allowed": True, "connector": args.connector, "profile": policy.profile.name})
    return EXIT_OK


def _command_ledger_show(args: argparse.Namespace, environ: Mapping[str, str] | None) -> int:
    records = Ledger(ledger_path(environ)).read()
    limit = max(args.limit, 0)
    _emit({"records": records[-limit:] if limit else []})
    return EXIT_OK


def run(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "profiles":
            return _command_profiles_validate(args, environ)
        if args.command == "gmail":
            return gmail_cli.dispatch(args, environ, _emit)
        if args.command == "check":
            return _command_check(args, environ)
        if args.command == "confluence":
            from scribe.confluence import cli as confluence_cli

            return confluence_cli.run_command(args, environ)
        if args.command == JIRA_COMMAND:
            return run_jira(args, environ)
        if args.command == "email":
            return run_email(args, environ)
        if args.command == AUTH_COMMAND:
            return run_auth(args, environ)
        return _command_ledger_show(args, environ)
    except ScribeError as exc:
        print(f"{APP_SLUG}: error: {exc}", file=sys.stderr)
        return EXIT_ERROR


def main() -> int:
    return run(environ=None)


__all__ = ["actor_name", "add_gate_arguments", "build_parser", "main", "mode_from_args", "run"]
