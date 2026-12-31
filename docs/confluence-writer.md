# Confluence writer

`scribe confluence create|update|attach` writes Confluence pages and attachments through the shared gate: dry-run by
default, `--apply` to write, scope checked first, every applied mutation audited in the `scribe.action/v1` ledger.
Code: `src/scribe/confluence/`.

## Setup

1. Allowlist spaces in the profile: `"confluence": {"allow_spaces": ["DOCS"]}`. An empty list refuses everything.
2. Create a write-credentials file (`0600`, not a symlink), default `$SCRIBE_CONFIG_DIR/confluence.credentials.local.json`,
   overridden by `--credentials` or `SCRIBE_CONFLUENCE_CREDENTIALS`. It is separate from any Collector credential.

```json
{
  "schema": "scribe.confluence-credentials/v1",
  "base_url": "https://wiki.example.org/wiki",
  "username": "demo@example.org",
  "token": "<api token>"
}
```

`username` selects basic auth; without it the token is sent as a bearer token. `base_url` must be `https` (plain
`http` only for loopback), without embedded credentials, query or fragment. Redirects are never followed.

## Commands

All take `--space KEY` (required), `--profile`, `--profiles`, `--credentials` and `--dry-run`/`--apply`.

```bash
scribe confluence create --space DOCS --title "Demo" --body-file page.md [--parent-id 123] [--format markdown|storage]
scribe confluence update --space DOCS --page-id 123 --body-file page.md [--title "New"] [--expected-version 7]
scribe confluence attach --space DOCS --page-id 123 --file diagram.png [--name other.png] [--comment "..."]
```

`--body-file -` reads stdin. Bodies are capped at 1 MiB, attachments at 25 MiB; input files must be regular files
(symlinks are refused).

- **Body formats.** `markdown` (default) converts a small subset (headings, paragraphs, emphasis, code, links,
  quotes, lists, tables, rules) to storage XHTML; raw HTML is escaped and non-http(s)/mailto links are dropped.
  `storage` takes raw storage XHTML, which must be well formed and declare no doctype or entities.
- **Scope.** The space is checked against `confluence.allow_spaces` before any credentials or network are used. For
  `update`, `attach` and `--parent-id`, the page's actual space is read from Confluence and must equal `--space`.
- **Optimistic locking.** `update` reads `version.number`. `--expected-version N` refuses (exit 4) when the page is
  not at `N`. Apply re-reads the page immediately before writing and refuses if the version moved since planning; the
  write itself sends `version + 1`, and an upstream `409` is also reported as a conflict.
- **Dry-run preview** (`scribe.plan/v1`): space, page id, previous and new version, body digest and a bounded unified
  diff of current vs proposed storage (at tag boundaries, 60 lines, 200 characters per line). An update that would
  change nothing reports `unchanged` and writes nothing.
- **Attachments** upload a new file, or a new version when the page already has an attachment of that name.
- **Create** refuses a title that already exists in the space.

## Audit

Ledger records (`connector: confluence`) hold identifiers, versions and digests only; no page text or file content.

| Operation | `before` | `after` | `undo` |
| --- | --- | --- | --- |
| `page.create` | none | `page_id`, `space`, `version`, digests | `trash_page_id` |
| `page.update` | `page_id`, `version`, digests | `page_id`, `previous_version`, `version`, digests | `page_id`, `restore_version` |
| `attachment.upload` | none | `page_id`, `attachment_id`, `version`, `size_bytes`, `file_sha256` | `delete_attachment_id` or `attachment_id` + `restore_version` |

Undo handles are recorded for an operator; the connector does not perform undo itself.

## Exit codes

`0` ok, `1` error or failed write, `3` refused by policy (JSON `allowed: false`), `4` version conflict.

## Testing

Tests use an in-memory fake transport (`tests/fake_confluence.py`) and a loopback HTTP server; nothing reaches a live
site.
