"""`scribe auth login google | setup jira|confluence | status`: repeatable write-credential setup.

Secrets come from a hidden prompt, stdin or an env file, never from a command argument. Prompts go to stderr so
stdout stays machine-readable JSON. Existing files are replaced only after confirmation (or `--yes`).
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
import webbrowser
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import IO, Any, Protocol

from scribe.atlassian_setup import BUILDERS, env_file_values, read_env_file
from scribe.auth_status import SERVICES, auth_status
from scribe.auth_store import write_credentials_file
from scribe.config import confluence_credentials_path, google_credentials_path, jira_credentials_path
from scribe.constants import (
    AUTH_COMMAND,
    AUTH_SECRET_MAX_CHARS,
    CONFLUENCE_CONNECTOR,
    EXIT_ERROR,
    EXIT_OK,
    GOOGLE_SCOPE_ALIASES,
    JIRA_CONNECTOR,
)
from scribe.errors import ConfigError
from scribe.google_http import Transport, UrllibTransport
from scribe.google_login import google_login, resolve_scopes

_PATHS = {JIRA_CONNECTOR: jira_credentials_path, CONFLUENCE_CONNECTOR: confluence_credentials_path}


class Prompter(Protocol):
    def ask(self, label: str) -> str: ...
    def ask_secret(self, label: str) -> str: ...
    def confirm(self, label: str) -> bool: ...


class ConsolePrompter:
    """Prompts on stderr. Secrets use a hidden prompt on a terminal and a plain stdin line otherwise."""

    def __init__(self, stdin: IO[str] | None = None, stderr: IO[str] | None = None) -> None:
        self._in = stdin or sys.stdin
        self._err = stderr or sys.stderr

    def _line(self, label: str) -> str:
        print(f"{label}: ", end="", file=self._err, flush=True)
        return self._in.readline().rstrip("\r\n")

    def ask(self, label: str) -> str:
        return self._line(label)

    def ask_secret(self, label: str) -> str:
        if self._in.isatty():
            return getpass.getpass(f"{label}: ", stream=self._err)
        return self._line(label)

    def confirm(self, label: str) -> bool:
        return self._line(f"{label} [y/N]").strip().lower() in ("y", "yes")


def register(sub: Any) -> None:
    auth = sub.add_parser(AUTH_COMMAND, help="set up and check write credentials (Google, Jira, Confluence)")
    commands = auth.add_subparsers(dest="auth_command", required=True)

    def common(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--credentials", help="credentials file to write (default: the configured location)")
        parser.add_argument("--yes", action="store_true", help="replace an existing file without asking")

    login = commands.add_parser("login", help="browser sign-in that writes Google credentials")
    login.add_argument("service", choices=["google"])
    common(login)
    login.add_argument("--client-secrets-file", help="OAuth client JSON downloaded from Google Cloud (not modified)")
    login.add_argument("--client-id", help="OAuth client ID (asked when omitted)")
    login.add_argument(
        "--scope",
        action="append",
        help=f"Gmail write scope: one of {', '.join(GOOGLE_SCOPE_ALIASES)} or its URL (default: modify)",
    )
    login.add_argument("--port", type=int, default=0, help="loopback port (default: any free port)")
    login.add_argument("--no-browser", action="store_true", help="print the sign-in URL instead of opening it")

    setup = commands.add_parser("setup", help="write Jira or Confluence credentials")
    setup.add_argument("service", choices=[JIRA_CONNECTOR, CONFLUENCE_CONNECTOR])
    common(setup)
    setup.add_argument("--base-url", help="site URL (asked when omitted)")
    setup.add_argument("--email", help="account email for basic auth (blank in the prompt for a bearer token)")
    setup.add_argument("--token-stdin", action="store_true", help="read the API token from the first line of stdin")
    setup.add_argument("--from-env-file", help="copy values from this env file (read only; never changed)")
    setup.add_argument("--env-prefix", help="variable prefix in the env file (default JIRA or CONFLUENCE)")

    status = commands.add_parser("status", help="check each credential with a read-only call")
    status.add_argument("service", nargs="*", choices=SERVICES, help="limit to these services")


def _secret(value: str, what: str) -> str:
    value = value.strip()
    if not value or len(value) > AUTH_SECRET_MAX_CHARS or any(ch in value for ch in "\r\n\x00"):
        raise ConfigError(f"{what} must be a non-empty single-line value")
    return value


def _client_from_file(path: str) -> tuple[str, str]:
    try:
        data = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"Cannot read client secrets file: {type(exc).__name__}") from exc
    block = next((data[k] for k in ("installed", "web") if isinstance(data, dict) and k in data), None)
    if not isinstance(block, dict) or not all(isinstance(block.get(k), str) for k in ("client_id", "client_secret")):
        raise ConfigError("Client secrets file needs an 'installed' object with client_id and client_secret")
    return block["client_id"], block["client_secret"]


def _confirmer(args: argparse.Namespace, prompter: Prompter, approved: bool = False) -> Callable[[Path], bool]:
    """Ask at write time unless `--yes` was given or this file was already approved before a slow step."""
    return lambda target: True if args.yes or approved else prompter.confirm(f"{target} exists. Replace it?")


def _emit(payload: Mapping[str, Any], out: IO[str]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True), file=out)


def _login_google(
    args: argparse.Namespace,
    environ: Mapping[str, str] | None,
    prompter: Prompter,
    out: IO[str],
    transport: Transport | None,
    open_browser: Callable[[str], object] | None,
) -> int:
    scopes = resolve_scopes(args.scope)
    if args.client_secrets_file:
        client_id, client_secret = _client_from_file(args.client_secrets_file)
    else:
        client_id = _secret(args.client_id or prompter.ask("OAuth client ID"), "Client ID")
        client_secret = _secret(prompter.ask_secret("OAuth client secret (hidden)"), "Client secret")
    target = google_credentials_path(args.credentials, environ)
    approved = args.yes
    if target.exists() and not approved:
        approved = prompter.confirm(f"{target} exists. Replace it after sign-in?")
        if not approved:
            raise ConfigError(f"Not replacing existing file: {target}")
    approved_existing = approved and target.exists()

    def print_only(url: str) -> bool:
        print(f"Open this URL to sign in:\n{url}", file=sys.stderr)
        return False

    launcher = open_browser or (print_only if args.no_browser else _open_and_print)
    payload = google_login(client_id, client_secret, scopes, transport or UrllibTransport(), launcher, port=args.port)
    written = write_credentials_file(target, payload, confirm_replace=_confirmer(args, prompter, approved_existing))
    _emit({"ok": True, "service": "google", "path": str(written), "scopes": payload["scopes"]}, out)
    return EXIT_OK


def _open_and_print(url: str) -> bool:
    print(f"Opening your browser to sign in. If nothing opens, visit:\n{url}", file=sys.stderr)
    return webbrowser.open(url)


def _setup_atlassian(
    args: argparse.Namespace,
    environ: Mapping[str, str] | None,
    prompter: Prompter,
    out: IO[str],
    stdin: IO[str],
) -> int:
    service = args.service
    imported = (
        env_file_values(service, read_env_file(args.from_env_file), args.env_prefix) if args.from_env_file else {}
    )
    base_url = args.base_url or imported.get("base_url") or prompter.ask(f"{service.capitalize()} base URL")
    email = args.email if args.email is not None else imported.get("email")
    if email is None:
        email = prompter.ask("Account email (blank to use a bearer token)")
    if args.token_stdin:
        token = stdin.readline()
    else:
        token = imported.get("token") or prompter.ask_secret("API token (hidden)")
    payload = BUILDERS[service](_secret(base_url, "Base URL"), email.strip() or None, _secret(token, "API token"))
    target = _PATHS[service](args.credentials, environ)
    written = write_credentials_file(target, payload, confirm_replace=_confirmer(args, prompter))
    _emit({"ok": True, "service": service, "path": str(written), "next": "scribe auth status"}, out)
    return EXIT_OK


def run_auth(
    args: argparse.Namespace,
    environ: Mapping[str, str] | None = None,
    *,
    prompter: Prompter | None = None,
    stdin: IO[str] | None = None,
    out: IO[str] | None = None,
    transport: Transport | None = None,
    open_browser: Callable[[str], object] | None = None,
) -> int:
    stdin, out = stdin or sys.stdin, out or sys.stdout
    prompter = prompter or ConsolePrompter(stdin)
    if args.auth_command == "status":
        services = tuple(args.service) or SERVICES
        results = auth_status(environ, services, transport)
        _emit({"services": results}, out)
        return EXIT_OK if all(r["state"] == "ok" for r in results) else EXIT_ERROR
    if args.auth_command == "login":
        return _login_google(args, environ, prompter, out, transport, open_browser)
    return _setup_atlassian(args, environ, prompter, out, stdin)
