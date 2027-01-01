# `--apply` output

Every connector prints the `scribe.plan/v1` report from `run_gate`. Each entry in `actions` carries, additively:

- `outcome`: for an applied action, the same identifier, count and flag metadata that the `scribe.action/v1` ledger
  records in `after` (for example `issue_key`, `page_id`, `draft_id`, `deduplicated: true`). It is `null` for planned,
  refused, skipped and failed actions, and when the ledger rejected the metadata.
- `reason`: for a failed action, the exception type plus the upstream HTTP status when the error carries one, for
  example `JiraHTTPError (HTTP 403)`. Response bodies, messages, content and credentials are never printed.

The ledger's `error` field is unchanged (`{"type": ...}`); the status appears in command output only.
