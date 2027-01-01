# Profiles, the dry-run/apply gate and the audit ledger

## Profiles (`scribe.profiles/v1`)

An owner-only (`0600`) JSON file, by default `$SCRIBE_CONFIG_DIR/profiles.local.json`
(else `$XDG_CONFIG_HOME/the_scribe/`, else `~/.config/the_scribe/`). Override with `--profiles` or
`SCRIBE_PROFILES_CONFIG`; choose a profile with `--profile` or `SCRIBE_PROFILE`.

```json
{
  "schema": "scribe.profiles/v1",
  "default_profile": "sandbox",
  "profiles": {
    "sandbox": {
      "jira": {"allow_projects": ["DEMO"]},
      "confluence": {"allow_spaces": ["DOCS"]},
      "email": {"allow_recipient_domains": ["example.org"]},
      "gmail": {"protected_labels": ["Keep-Forever"]}
    }
  }
}
```

- Entries are exact. Partial wildcards (`DEM*`, `*.example.org`), addresses in the domain list, and unknown sections
  or keys are rejected.
- The single entry `"*"` is accepted in `jira.allow_projects`, `confluence.allow_spaces` and
  `email.allow_recipient_domains`. It allows any *valid* target of that kind (malformed keys, addresses and domains
  are still refused). It does not apply to `gmail.protected_labels`. Use it only in a profile whose owner accepts
  writing anywhere; dry-run by default, the ledger, protected labels and the CUI send refusal are unchanged.
- A missing list is empty, and an empty allowlist refuses every target.
- Jira targets are issue keys (`DEMO-12`) or project keys; the project must be listed.
- Email recipients must be bare addresses whose domain exactly matches an entry (subdomains do not match).
- Gmail labels match `protected_labels` case-insensitively; an action touching one is refused.

## The gate

Connectors build `PlannedAction`s and call `scribe.gate.run_gate`. The gate:

1. validates the plan and checks every action against the policy; one violation refuses the whole batch;
2. in dry-run mode (default) returns a `scribe.plan/v1` report and performs no side effects;
3. with `apply=True`, first proves the ledger is writable, then runs actions in order, appending a ledger record for
   each. A failure is recorded by exception type only and skips the remaining actions.

Mutating subcommands add the shared flags with `scribe.cli.add_gate_arguments` (`--dry-run` default, `--apply`,
mutually exclusive).

## Ledger (`scribe.action/v1`)

JSONL at `$SCRIBE_STATE_DIR/actions.jsonl` (else `$XDG_STATE_HOME/the_scribe/`, else `~/.local/state/the_scribe/`),
directory `0700`, file `0600`, opened append-only under an exclusive lock. The ledger refuses symlinks, loose
permissions, a torn final line, and a location inside a Git working tree that does not gitignore it.

Fields: `schema`, `action_id`, `batch_id`, `timestamp` (UTC), `actor`, `profile`, `connector`, `operation`,
`target_id`, `status` (`applied`, `failed`, `dry-run`), `before`, `after`, `undo`, `error`.

`before`, `after`, `undo` and `error` hold small JSON values: identifiers, versions, counts, digests and undo
handles. Keys naming content or secrets (`body`, `text`, `token`, `password`, ...) and strings over 256 characters
are refused; derived keys such as `body_sha256` or `body_length` are allowed.
