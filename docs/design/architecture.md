# The Scribe Architecture

## Purpose and boundary

`the_collector` is read-only Bronze acquisition: connectors observe upstream systems and retain immutable bytes.
`the_scribe` is the separate, write-capable companion. Keeping write credentials, OAuth scopes and safety gates in
their own program means a read-only collection run cannot mutate Jira, Confluence, email or Gmail.

| Concern | the_collector | the_scribe |
| --- | --- | --- |
| Upstream access | read-only scopes | write scopes, per connector |
| Credentials | collector config directory | separate `0600` files; never reuse collector tokens |
| Default behavior | collect | plan only (`--dry-run`) |
| Local record | `collector.receipt/v1` | `scribe.action/v1` ledger |

The Scribe does not import or call the Collector. It shares conventions (stdlib only, `0700`/`0600` private files,
symlink refusal, public-repository hygiene), not code or configuration.

## Modules (`src/scribe/`)

- `constants.py`: names, schema identifiers, environment keys, exit codes, metadata limits.
- `config.py`: configuration and state locations, actor name.
- `private_fs.py`: owner-only directory and file helpers.
- `profiles.py`: `scribe.profiles/v1` parsing into per-connector allowlists.
- `policy.py`: fail-closed target checks run before any network call.
- `gate.py`: the shared plan/apply wrapper (`PlannedAction`, `run_gate`, `GateReport`).
- `ledger.py`: append-only `scribe.action/v1` JSONL writer and reader.
- `google_oauth.py`, `google_http.py`, `gmail_client.py`: Google write-OAuth and the Gmail REST client, shared by
  email and Gmail cleanup ([details](../google-write-oauth-and-gmail-client.md)).
- `email_compose.py`, `email_command.py`: the email writer ([details](../email-writer.md)).
- `cli.py`: argument parsing, shared `--dry-run`/`--apply` flags, `profiles`, `check` and `ledger` commands.

## Invariants for connectors

1. Build `PlannedAction`s and run them through `run_gate`; never mutate outside the gate.
2. Check scope with `Policy` before any network call, including reads that precede a write.
3. Prefer reversible operations (drafts over sends; archive, label or trash over delete) and return undo handles in
   `ActionOutcome.undo`.
4. Put only identifiers, versions, counts and digests in previews and ledger metadata.
5. Keep write credentials in separate owner-only files.

Connectors: [Jira writer](../jira-writer.md).
See [profiles, gate and ledger](../profiles-and-audit-ledger.md) for formats.

- [`--apply` output](../apply-output.md): outcome IDs and failure status in reports.
- [Confluence writer](../confluence-writer.md): `src/scribe/confluence/`.
- [Gmail cleanup engine](../gmail-cleanup.md): `src/scribe/gmail_cleanup/`.
