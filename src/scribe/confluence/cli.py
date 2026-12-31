"""`scribe confluence create|update|attach`: dry-run by default, `--apply` to write."""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from scribe.cli import add_gate_arguments, mode_from_args
from scribe.config import actor_name, confluence_credentials_path, ledger_path, profiles_path
from scribe.confluence.client import ConfluenceClient, HttpTransport, Transport
from scribe.confluence.credentials import load_credentials
from scribe.confluence.errors import ConfluenceError, VersionConflict
from scribe.confluence.writer import ConfluenceAction, ConfluenceWriter
from scribe.constants import (
    CONFLUENCE_CONNECTOR,
    CONFLUENCE_FORMATS,
    CONFLUENCE_MAX_ATTACHMENT_BYTES,
    CONFLUENCE_MAX_BODY_BYTES,
    ENV_PROFILE,
    EXIT_CONFLICT,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_REFUSED,
    MODE_APPLY,
    PLAN_SCHEMA,
    STATUS_FAILED,
)
from scribe.errors import PolicyRefusal
from scribe.gate import run_gate
from scribe.ledger import Ledger
from scribe.policy import Policy
from scribe.profiles import load_profiles


def register(sub: Any) -> None:
    """Add the `confluence` command group to the root subparsers."""
    group = sub.add_parser("confluence", help="Confluence writer: create/update pages, upload attachments")
    actions = group.add_subparsers(dest="confluence_command", required=True)

    def common(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--profiles", help="profiles file (default: SCRIBE_PROFILES_CONFIG or the config dir)")
        parser.add_argument("--profile", help="profile name (default: SCRIBE_PROFILE or the manifest default)")
        parser.add_argument("--credentials", help="Confluence write credentials file (separate 0600 file)")
        parser.add_argument(
            "--space", required=True, help="space key; must be in the profile's confluence.allow_spaces"
        )
        add_gate_arguments(parser)

    def body_args(parser: argparse.ArgumentParser, required: bool) -> None:
        parser.add_argument("--body-file", required=required, help="body file, or '-' for stdin")
        parser.add_argument("--format", choices=CONFLUENCE_FORMATS, default="markdown", help="body format")

    create = actions.add_parser("create", help="create a page")
    common(create)
    create.add_argument("--title", required=True)
    create.add_argument("--parent-id", help="parent page id (must be in the same space)")
    body_args(create, True)

    update = actions.add_parser("update", help="update a page with a version check")
    common(update)
    update.add_argument("--page-id", required=True)
    update.add_argument("--title", help="new title (default: keep)")
    update.add_argument("--expected-version", type=int, help="refuse unless the page is at this version")
    body_args(update, False)

    attach = actions.add_parser("attach", help="upload an attachment (a same-named one gets a new version)")
    common(attach)
    attach.add_argument("--page-id", required=True)
    attach.add_argument("--file", required=True, dest="attach_file", help="file to upload")
    attach.add_argument("--name", help="attachment name (default: the file name)")
    attach.add_argument("--comment", help="attachment comment")


def _read_input(spec: str, limit: int, what: str) -> bytes:
    """Read a regular, non-symlink file (or '-' for stdin), bounded by `limit`."""
    if spec == "-":
        data = sys.stdin.buffer.read(limit + 1)
    else:
        path = Path(spec).expanduser()
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except OSError as exc:
            raise ConfluenceError(f"Cannot open {what}: {exc.strerror or exc}") from None
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise ConfluenceError(f"{what} must be a regular file")
            data = handle.read(limit + 1)
    if len(data) > limit:
        raise ConfluenceError(f"{what} exceeds {limit} bytes")
    return data


def _body_text(spec: str) -> str:
    try:
        return _read_input(spec, CONFLUENCE_MAX_BODY_BYTES, "body").decode("utf-8")
    except UnicodeDecodeError:
        raise ConfluenceError("Body is not valid UTF-8") from None


def _emit(payload: Mapping[str, Any]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True))


def _build_plan(args: argparse.Namespace, writer: ConfluenceWriter) -> ConfluenceAction | None:
    if args.confluence_command == "create":
        return writer.plan_create(args.space, args.title, _body_text(args.body_file), args.format, args.parent_id)
    if args.confluence_command == "update":
        body = _body_text(args.body_file) if args.body_file else None
        return writer.plan_update(args.space, args.page_id, body, args.format, args.title, args.expected_version)
    data = _read_input(args.attach_file, CONFLUENCE_MAX_ATTACHMENT_BYTES, "attachment")
    return writer.plan_attach(args.space, args.page_id, args.name or Path(args.attach_file).name, data, args.comment)


def open_transport(credentials_file: str | None, environ: Mapping[str, str] | None) -> Transport:
    """Build the live transport. Tests patch this; nothing else in the connector opens a connection."""
    return HttpTransport(load_credentials(credentials_file, environ))


def run_command(args: argparse.Namespace, environ: Mapping[str, str] | None = None) -> int:
    env = os.environ if environ is None else environ
    manifest = load_profiles(profiles_path(args.profiles, env))
    policy = Policy(manifest.select(args.profile or env.get(ENV_PROFILE, "").strip() or None))
    try:
        policy.check_confluence_space(args.space)  # fail closed before credentials or network are touched
        writer = ConfluenceWriter(ConfluenceClient(open_transport(args.credentials, env)), policy)
        action = _build_plan(args, writer)
    except PolicyRefusal as exc:
        _emit({"allowed": False, "connector": CONFLUENCE_CONNECTOR, "reason": str(exc)})
        return EXIT_REFUSED
    except VersionConflict as exc:
        _emit({"ok": False, "conflict": True, "reason": str(exc)})
        return EXIT_CONFLICT
    if action is None:
        _emit(
            {"schema": PLAN_SCHEMA, "mode": mode_from_args(args), "ok": True, "counts": {"unchanged": 1}, "actions": []}
        )
        return EXIT_OK
    report = run_gate(
        [action],
        apply=mode_from_args(args) == MODE_APPLY,
        policy=policy,
        ledger=Ledger(ledger_path(env)),
        executor=writer.execute,
        actor=actor_name(env),
    )
    _emit(report.to_dict())
    if report.refused:
        return EXIT_REFUSED
    if any(result.reason == VersionConflict.__name__ for result in report.actions if result.status == STATUS_FAILED):
        return EXIT_CONFLICT
    return EXIT_OK if report.ok else EXIT_ERROR


__all__ = ["confluence_credentials_path", "open_transport", "register", "run_command"]
