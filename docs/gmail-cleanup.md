# Gmail cleanup engine

Rule-based mailbox cleanup (`archive`, `label`, `mark-read`, `trash`) that is dry-run by default, never deletes
permanently, and can be undone per run. Every change goes through the shared gate and the `scribe.action/v1` ledger.

## Commands

```bash
scribe gmail cleanup --rules cleanup-rules.json            # dry run: counts by rule and sender domain
scribe gmail cleanup --rules cleanup-rules.json --apply --rules-digest <digest>
scribe gmail undo <run-id>                                 # dry run
scribe gmail undo <run-id> --apply
```

Rules default to `$SCRIBE_GMAIL_RULES`, else `gmail-cleanup-rules.json` in the config directory (`0600`, no symlinks).
`--apply` requires the `rules_digest` printed by a dry run of the same rules and protected labels, so an apply
always follows a preview. The run id is the `batch_id` of the apply report and of its ledger records.

## Rules (`scribe.gmail-rules/v1`)

```json
{
  "schema": "scribe.gmail-rules/v1",
  "rules": [
    {"name": "newsletters", "query": "from:news@example.org", "min_age_days": 30, "action": "archive"},
    {"name": "tag-receipts", "query": "from:billing@example.org", "min_age_days": 7,
     "action": "label", "label": "Cleaned", "max_batch": 50}
  ]
}
```

`name` is unique (`a-z0-9_-`); `min_age_days` is 1-3650; `max_batch` defaults to 100 (maximum 500) and caps the
messages one rule touches per run. `label` names an existing label (labels are never created) and is valid only with
the `label` action. Unknown keys are rejected. There is no permanent delete.

## Guards

- **Specific queries only.** A query must hold a positive `from:`, `to:`, `cc:`, `list:`, `subject:`, `category:`,
  `label:` or `filename:` term (not `inbox`, `unread`, `primary`, wildcards or very short values). Empty queries,
  `OR`, `{...}` alternatives and `in:` operators are refused when the file is loaded. The engine adds the age
  limit, the action's own scope and protected-label exclusions itself.
- **Protected mail is never touched.** `gmail.protected_labels` from the profile, plus starred, important, draft
  and sent mail, are excluded from the search and re-checked against each message's labels, again immediately
  before each batch is modified. A rule that would add or remove a protected label (for example archiving while
  `INBOX` is protected) refuses the whole run before any Gmail call.
- **One rule per message.** A message matched by an earlier rule is not touched by later ones.
- **Metadata only.** The client fetches label IDs and sender domain, never subjects, snippets or bodies. Dry runs
  and the ledger hold rule names, counts, domain counts, message IDs and label IDs.

## Undo

Each applied batch records the exact message IDs it changed and the inverse label delta (at most 100 IDs per
record). `scribe gmail undo <run-id>` replays them newest first, skips mail deleted since, leaves alone mail that was starred or given a protected label after the run (the dry run
counts these as `skipped_protected`), and records each undo so repeating it finds nothing left to do. A run that failed part-way is undoable for the batches that applied.

## Gmail client

The engine uses the shared `scribe.gmail_client.GmailClient` (the email writer's Gmail REST client and Google
write-OAuth) through a thin adapter, `scribe.gmail_cleanup.client.CleanupGmail`: label listing, search,
metadata fetch and `batchModify`. Credentials come from `--credentials`, `SCRIBE_GOOGLE_CREDENTIALS` or the default
Google write credentials file, and must hold `gmail.modify` (or full Gmail access); otherwise the command stops before
any network call. Message reads request only label IDs, the date and the `From` header (a `fields` mask drops
subject, snippet and body). Tests run the real client against an in-memory fake transport
(`tests/google_fakes.py`); nothing here calls a live system.
