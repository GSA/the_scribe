# Email writer (`scribe email`)

Draft-first Gmail composition. Uses the shared [Google write-OAuth and Gmail client](google-write-oauth-and-gmail-client.md).

```bash
scribe email draft --profile sandbox --to a@example.org --subject "Weekly note" --body-file note.txt          # plan
scribe email draft --profile sandbox --to a@example.org --subject "Weekly note" --body-file note.txt --apply  # create draft
scribe email send  --profile sandbox --to a@example.org --subject "Weekly note" --body-file note.txt --apply  # send
```

- `--to`, `--cc`, `--bcc` take one or more bare addresses; `--body-file -` reads stdin. Bodies are plain text, up to
  1 MiB; headers with line breaks are refused.
- **Dry-run by default.** Without `--apply` nothing is sent, no credentials are read and the ledger is untouched.
- **Recipient allowlist.** Every to/cc/bcc address must be at a domain listed in `email.allow_recipient_domains`
  (empty list refuses all). One violation refuses the command before any network call (exit `3`).
- **CUI guard.** `send` refuses (exit `3`) when the subject or body carries CUI banner or portion markings (`CUI`,
  `(CUI)`, Controlled Unclassified Information, `CONTROLLED//...` banners or a line holding only `CONTROLLED`,
  FOUO/For Official Use Only, SBU), after Unicode normalization. The ordinary word "controlled" in a sentence is not
  a marking. The check is a heuristic: unmarked sensitive content is not detected. `draft` is allowed and reports
  `cui_marked` so a human reviews it in Gmail first.
- **CUI to internal domains.** A CUI-marked `send` is allowed only if every To, Cc and Bcc address is at a domain
  listed in `email.allow_cui_recipient_domains` (exact match, no subdomains, no wildcards; absent or empty refuses
  all). This list is separate from `allow_recipient_domains`, so a recipient must be in both. Example:
  `"email": {"allow_recipient_domains": ["example.org"], "allow_cui_recipient_domains": ["example.org"]}`.
- **Audit.** Each applied action appends a `scribe.action/v1` record (`email` / `draft.create` or `message.send`)
  with the draft or message ID, thread ID and recipient domain counts as `recipient_domains`
  (a list of `{domain, count}` records, so domains are never used as ledger keys). Subject and body are stored only as SHA-256
  digests in previews; addresses and bodies are never recorded. A draft records `undo: {delete_draft: <id>}`.
- Credentials: `--credentials` or `SCRIBE_GOOGLE_CREDENTIALS`. Drafts need the `gmail.compose` (or `modify`) scope;
  sending needs `gmail.send`, `compose` or `modify`.
