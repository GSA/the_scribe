# the_scribe

Safe write-side companion to [`the_collector`](https://github.com/GSA/the_collector): dry-run-first writers for
Jira, Confluence, email and Gmail cleanup, with scope allowlists and an append-only audit ledger.

The Collector stays strictly read-only. The Scribe holds the write credentials, OAuth scopes and safety gates in a
separate program so that read-only collection can never mutate anything.

## Status

The foundation is profiles and allowlists, the shared dry-run/apply gate, and the `scribe.action/v1`
audit ledger. The Jira, Confluence, email and Gmail cleanup writers build on it; see Connectors below.

## Install and check

Requires Python 3.14+ and no third-party runtime dependencies.

```bash
python3 -m pip install -e .
scribe --help
scribe profiles validate --profiles ~/.config/the_scribe/profiles.local.json
scribe check --profile work jira DEMO-12
scribe ledger show --limit 20
```

`scribe check` exits `3` when a target is outside the profile. `scribe ledger show` prints the newest records.

## Safety model

- **Dry-run by default.** A mutating command plans and prints a `scribe.plan/v1` preview. Nothing changes upstream
  or in the ledger unless `--apply` is passed explicitly.
- **Fail-closed allowlists.** A profile lists the Jira projects, Confluence spaces and recipient domains a run may
  touch, and the Gmail labels it must not. Empty or missing means nothing is allowed. One out-of-scope target
  refuses the whole batch before any network call.
- **Audit ledger.** Every applied mutation appends a `0600` JSONL `scribe.action/v1` record with identifiers,
  digests and undo handles, never bodies or secrets.
- **Private files.** Profiles and the ledger must be owner-only regular files; symlinks are refused.

Connectors: [email writer](docs/email-writer.md), [Gmail cleanup](docs/gmail-cleanup.md), [Jira writer](docs/jira-writer.md), [Confluence writer](docs/confluence-writer.md).

Setup: [credential setup](docs/credential-setup.md).

Details: [profiles and ledger](docs/profiles-and-audit-ledger.md) and [architecture](docs/design/architecture.md).

## Public repository

This repository is public and holds only synthetic examples (`example.org`, `DEMO-1`). Keep real organization
names, project keys, URLs, addresses and credentials out of code, docs, tests and commits.
See [AGENTS.md](AGENTS.md) and [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Public domain in the United States and waived worldwide under [CC0 1.0](LICENSE.md).
