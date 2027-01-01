# Jira writer

`scribe jira` creates and changes Jira issues through the shared gate: every command is a **dry run unless `--apply`
is passed**, scope is checked against the profile's `jira.allow_projects` before any network call, and each applied
mutation is appended to the `scribe.action/v1` ledger. It targets Jira REST API v2 (wiki-markup text) and works
through a gateway: the base URL may carry a path prefix and extra headers.

```bash
scribe jira --profile work comment DEMO-1 --body-file note.txt              # preview
scribe jira --profile work comment DEMO-1 --body-file note.txt --idempotency-key run-42 --apply
scribe jira --profile work create --project DEMO --type Task --summary "Synthetic" --idempotency-key run-42
scribe jira --profile work update DEMO-1 --summary "New" --add-label triaged --fields-file fields.json
scribe jira --profile work transition DEMO-1 --to "In Progress"
scribe jira --profile work attach DEMO-1 ./report.pdf --name report.pdf
```

`--profiles`, `--profile` and `--credentials` go before the subcommand. Exit codes: `0` ok, `1` failure,
`3` refused by the profile (nothing ran).

## Credentials

Write credentials live in their own `0600` file, never the Collector's: `$SCRIBE_JIRA_CREDENTIALS`, else
`jira-credentials.local.json` in the config directory (or `--credentials`). Dry runs do not read it.

```json
{
  "schema": "scribe.jira-credentials/v1",
  "base_url": "https://jira-gateway.example.org/prefix",
  "api_prefix": "/rest/api/2",
  "auth": {"type": "bearer", "token": "..."},
  "headers": {"x-api-key": "..."}
}
```

`deployment` is optional: `server` (default; Jira Server or Data Center) or `cloud`. It picks the issue search used by
`create --idempotency-key`: `GET /search` for `server`, `GET /search/jql` for `cloud`, because Jira Cloud is removing
`/search` ([CHANGE-2046](https://developer.atlassian.com/changelog/#CHANGE-2046)). Set `api_prefix` to the version your
gateway exposes; Atlassian documents `/rest/api/3/search/jql` for Cloud.

`auth.type` is `bearer` (`token`) or `basic` (`username`, `password`). `base_url` must be `https` (plain `http` only
for loopback tests) and has no userinfo. Redirects are never followed and requests are never retried.

## Commands

| Command | Scope checked | Records in the ledger (`after`) | Undo handle |
| --- | --- | --- | --- |
| `comment ISSUE` | issue's project | `comment_id`, body length and digest | `delete_comment` |
| `create --project P --type T --summary S` | `P` | `issue_key`, `issue_id` | `delete_issue` |
| `update ISSUE` | issue's project | changed field names | none (record the `before` yourself if needed) |
| `transition ISSUE --to X` | issue's project | `transition_id`, new status | `transition_back_to` |
| `attach ISSUE FILE` | issue's project | `attachment_id`, size, digest | `delete_attachment` |

- `--to` accepts a transition id, a transition name or the target status name; an ambiguous name fails (use the id).
- `update` and `create` take extra (custom) fields as a JSON object in `--fields-file`; `project`, `issuetype`,
  `summary`, `description` and `labels` have their own options and are refused there, so neither a file nor a caller of the
  planners can move an issue out of scope.
- Text options take inline text or `--body-file`/`--description-file` (`-` reads stdin).
- Attachments must be regular, non-symlink files up to 50 MB with a plain file name. The dry run shows the name,
  size and SHA-256. The digest is checked again when the same process applies the preview; a separate `--apply` run
  is a fresh plan and uploads whatever the file holds then.

## Previews and the ledger

Previews and ledger records hold issue keys, field names, lengths and SHA-256 digests (summaries included); comment and description text
never enters the ledger. A failed call is recorded by exception type only.

## Retries

- **Comments** are not re-posted when an identical comment already exists on the issue (newest 500 scanned). With
  `--idempotency-key K` the comment ends with a `scribe-key:K` line and any comment with that exact line counts as posted,
  even when the text changed. `--allow-duplicate` disables the check, also when a key is given (the line is still added).
- **Create** with `--idempotency-key K` adds a `scribe-idem-<digest>` label and, before creating, searches the project
  for it; a hit returns the existing issue key. Without a key a retry creates another issue.
- **Transition** to a status the issue already has is a no-op, even when the workflow still offers the transition. **Attach** skips a file only when an attachment with the same name and size
  has byte-identical content (downloaded and compared by SHA-256); the ledger `after` then carries `skipped: true` and
  `skip_reason`. Different or unreadable content is uploaded. **Update** is naturally repeatable.

The checks read from Jira and are best effort: two concurrent runs with the same key can still both post.

## Modules

`jira_credentials.py` (credentials file), `jira_client.py` (stdlib HTTP client), `jira_writer.py` (planning and the
executor, with an injectable client so tests use a fake), `jira_cli.py` (the `scribe jira` command group). No test or
fixture touches a live system; the client test talks to a loopback server.
