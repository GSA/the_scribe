# Credential setup

`scribe auth` creates the Scribe's own write credentials. It never reads or reuses the Collector's read-only
credentials, and it never changes a file you import from. Every file is written `0600` in a `0700` directory; symlinks
are refused and an existing file is replaced only after you confirm (or pass `--yes`). Tokens are read from a hidden
prompt, stdin or an env file, never from a command argument. Output is JSON on stdout; prompts go to stderr.

Files go to `$SCRIBE_CONFIG_DIR` (default `~/.config/the_scribe`) unless `--credentials PATH` or the per-service
variable (`SCRIBE_GOOGLE_CREDENTIALS`, `SCRIBE_JIRA_CREDENTIALS`, `SCRIBE_CONFLUENCE_CREDENTIALS`) says otherwise.

## Google (Gmail write access)

1. In Google Cloud, enable the Gmail API, configure the OAuth consent screen (add yourself as a test user) and create
   an OAuth client of type **Desktop app**. Download its JSON.
2. Run `scribe auth login google --client-secrets-file client.json` (or pass `--client-id` and enter the secret at the
   hidden prompt). It opens your browser, listens on `127.0.0.1` only, uses PKCE and writes
   `google-write.local.json`. Use `--no-browser` to print the URL instead.

Scopes (`--scope`, repeatable; default `modify`): `modify` covers drafts, sending, labels and cleanup;
`compose`, `send`, `labels` and `full` are also accepted. Read-only scopes are refused. Google may grant fewer scopes
than requested; only granted scopes are recorded. If Google returns no refresh token, revoke the app's access in your
Google account and run the login again.

## Jira and Confluence

```
scribe auth setup jira
scribe auth setup confluence
```

Each asks for the base URL, the account email and the API token (hidden). Leave the email blank to store a bearer
(personal access token) instead of basic auth. For Confluence Cloud the base URL ends in `/wiki`. Scripted use:
`--base-url URL --email EMAIL --token-stdin` with the token on the first stdin line.

To copy values that already hold write access, name an env file: `--from-env-file PATH`. It is parsed, not sourced, and
left untouched. It is read for `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN` (`CONFLUENCE_...` for Confluence);
`--env-prefix NAME` selects `NAME_BASE_URL` and so on. Flags override imported values; missing values are prompted.

Token permissions to request (the token acts as you, so your account also needs the matching project or space rights):

| System | Unscoped API token | Scoped API token (granular scopes) |
| --- | --- | --- |
| Jira | your account's Jira permissions | `read:jira-work`, `write:jira-work`, `read:jira-user` (status check) |
| Confluence | your account's space permissions | `read:page:confluence`, `write:page:confluence`, `write:attachment:confluence`, `read:user:confluence` (status check) |

A data-center personal access token needs the same permissions on the target projects or spaces.

## Check

`scribe auth status [google] [jira] [confluence]` makes one read-only call per credential (Gmail profile, Jira
`myself`, Confluence current user) and reports `state` (`ok`, `missing`, `invalid` for a file problem, `failed` for
a rejected call), the account, the granted Google scopes and the file path. It never prints secrets. Exit code 0 only
when every checked service is `ok`.

Modules: `auth_cli.py` (commands), `google_login.py` (PKCE loopback flow), `atlassian_setup.py` (payloads and env
import), `auth_status.py`, `auth_store.py` (safe file writer).
