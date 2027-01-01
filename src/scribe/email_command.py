"""`scribe email draft|send`: draft-first Gmail composition with allowlisted recipients and a CUI guard.

`draft` creates a Gmail draft for human review. `send` delivers immediately. Both are dry-run unless `--apply` is
given, check every recipient (to, cc and bcc) against `email.allow_recipient_domains` before any network call, and
audit only identifiers, digests and recipient domain counts. A CUI-marked message is sent only if every
recipient is at an `email.allow_cui_recipient_domains` domain.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import uuid
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from scribe.config import actor_name, google_credentials_path, ledger_path, profiles_path
from scribe.constants import (
    EMAIL_BODY_MAX_BYTES,
    EMAIL_CONNECTOR,
    EMAIL_OP_DRAFT,
    EMAIL_OP_SEND,
    ENV_PROFILE,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_REFUSED,
    MODE_APPLY,
    MODE_DRY_RUN,
    STATUS_REFUSED,
)
from scribe.email_compose import MessageSpec, build_mime, cui_markings
from scribe.errors import GateError, PolicyRefusal
from scribe.gate import ActionOutcome, ActionResult, GateReport, PlannedAction, run_gate
from scribe.gmail_client import GmailClient, base64url_message
from scribe.google_http import Transport, UrllibTransport
from scribe.google_oauth import AccessTokenProvider, load_google_credentials
from scribe.ledger import Ledger
from scribe.policy import Policy
from scribe.profiles import load_profiles


def default_transport() -> Transport:
    return UrllibTransport()


def register_email(sub: Any) -> None:
    """Add the `email` command group to the root subparsers."""
    from scribe.cli import add_gate_arguments  # deferred: cli imports this module

    email = sub.add_parser("email", help="draft-first email writer (Gmail)")
    email_sub = email.add_subparsers(dest="email_command", required=True)
    for name, help_text in (
        ("draft", "create a Gmail draft for human review (dry-run unless --apply)"),
        ("send", "send a message to allowlisted recipients (dry-run unless --apply; refuses CUI-marked mail)"),
    ):
        parser = email_sub.add_parser(name, help=help_text)
        parser.add_argument(
            "--profiles", help="profiles file (default: SCRIBE_PROFILES_CONFIG or the config directory)"
        )
        parser.add_argument("--profile", help="profile name (default: SCRIBE_PROFILE or the manifest default)")
        parser.add_argument("--credentials", help="Google write credentials file (default: SCRIBE_GOOGLE_CREDENTIALS)")
        parser.add_argument("--to", nargs="+", required=True, metavar="ADDRESS")
        parser.add_argument("--cc", nargs="+", default=[], metavar="ADDRESS")
        parser.add_argument("--bcc", nargs="+", default=[], metavar="ADDRESS")
        parser.add_argument("--subject", required=True)
        parser.add_argument("--body-file", required=True, metavar="PATH", help="plain-text body file, or - for stdin")
        add_gate_arguments(parser)


def _read_body(source: str) -> str:
    try:
        if source == "-":
            data = sys.stdin.read(EMAIL_BODY_MAX_BYTES + 1)
        else:
            with open(Path(source).expanduser(), encoding="utf-8") as handle:
                data = handle.read(EMAIL_BODY_MAX_BYTES + 1)
    except (OSError, UnicodeDecodeError) as exc:
        raise GateError(f"Cannot read message body: {type(exc).__name__}") from exc
    if len(data.encode("utf-8")) > EMAIL_BODY_MAX_BYTES:
        raise GateError(f"Message body is larger than {EMAIL_BODY_MAX_BYTES} bytes")
    return data


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _domain_counts(recipients: tuple[str, ...]) -> list[dict[str, Any]]:
    """Counts as fixed-key records: domains are data, never ledger metadata keys (a domain can look like content)."""
    counts = Counter(address.rsplit("@", 1)[-1].lower() for address in recipients)
    return [{"domain": domain, "count": count} for domain, count in sorted(counts.items())]


def _emit(payload: Mapping[str, Any]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True))


def run_email(args: argparse.Namespace, environ: Mapping[str, str] | None) -> int:
    env = os.environ if environ is None else environ
    apply = bool(args.apply)
    send = args.email_command == "send"
    spec = MessageSpec(
        to=tuple(args.to), cc=tuple(args.cc), bcc=tuple(args.bcc), subject=args.subject, body=_read_body(args.body_file)
    )
    mime = build_mime(spec)
    markings = cui_markings(spec.subject, spec.body)
    counts = _domain_counts(spec.recipients)
    operation = EMAIL_OP_SEND if send else EMAIL_OP_DRAFT
    action = PlannedAction(
        connector=EMAIL_CONNECTOR,
        operation=operation,
        target_id=f"{'message' if send else 'draft'}:{_digest(mime.decode('utf-8', 'replace'))[:16]}",
        scope=spec.recipients,
        preview={
            "recipient_count": len(spec.recipients),
            "recipient_domains": counts,
            "subject_sha256": _digest(spec.subject),
            "body_sha256": _digest(spec.body),
            "body_length": len(spec.body.encode("utf-8")),
            "cui_marked": bool(markings),
        },
    )

    manifest = load_profiles(profiles_path(args.profiles, env))
    policy = Policy(manifest.select(args.profile or env.get(ENV_PROFILE, "").strip() or None))

    if send and markings and not policy.allows_cui_to(spec.recipients):
        reason = (
            f"Refusing to send: CUI markings detected ({', '.join(markings)}) and not every recipient is at an "
            "email.allow_cui_recipient_domains domain; create a draft for review instead"
        )
        report = GateReport(mode=MODE_APPLY if apply else MODE_DRY_RUN, batch_id=uuid.uuid4().hex)
        report.actions.append(ActionResult(action, STATUS_REFUSED, reason))
        _emit(report.to_dict())
        return EXIT_REFUSED

    client: GmailClient | None = None
    if apply:
        try:
            policy.check(EMAIL_CONNECTOR, spec.recipients)
        except PolicyRefusal:
            pass  # run_gate reports the refusal (exit 3) without needing credentials
        else:
            transport = default_transport()
            credentials = load_google_credentials(google_credentials_path(args.credentials, env))
            client = GmailClient(AccessTokenProvider(credentials, transport), transport)

    raw = base64url_message(mime)

    def execute(planned: PlannedAction) -> ActionOutcome:
        assert client is not None
        if send:
            sent = client.send_message(raw)
            after = {"message_id": sent.get("id"), "thread_id": sent.get("threadId"), "recipient_domains": counts}
            return ActionOutcome(after=after)
        created = client.create_draft(raw)
        message = created.get("message") or {}
        after = {
            "draft_id": created.get("id"),
            "message_id": message.get("id"),
            "thread_id": message.get("threadId"),
            "recipient_domains": counts,
        }
        return ActionOutcome(after=after, undo={"delete_draft": created.get("id")})

    report = run_gate(
        [action],
        apply=apply,
        policy=policy,
        ledger=Ledger(ledger_path(env)),
        executor=execute,
        actor=actor_name(env),
    )
    _emit(report.to_dict())
    if report.refused:
        return EXIT_REFUSED
    return EXIT_OK if report.ok else EXIT_ERROR
