# Google write-OAuth and Gmail client

Shared by the email writer and the Gmail cleanup engine. Stdlib only; tests inject a fake transport.

## Credentials (`scribe.google-credentials/v1`)

An owner-only (`0600`) JSON file, by default `$SCRIBE_CONFIG_DIR/google-write.local.json`; override with
`SCRIBE_GOOGLE_CREDENTIALS`. Keep it separate from anything the Collector uses.

```json
{
  "schema": "scribe.google-credentials/v1",
  "client_id": "synthetic-client.apps.example.org",
  "client_secret": "...",
  "refresh_token": "...",
  "scopes": ["https://www.googleapis.com/auth/gmail.compose"]
}
```

Only Gmail write scopes (`compose`, `send`, `modify`, `labels`, full access) are accepted; a file listing a
read-only scope is refused. Symlinks and loose permissions are refused.

## Modules (`src/scribe/`)

- `google_oauth.py`: `load_google_credentials`, `AccessTokenProvider` (refresh-token exchange, cached until near
  expiry, scope check against both the file and Google's grant).
- `google_http.py`: `HttpRequest`/`HttpResponse`, `UrllibTransport` (HTTPS to allowlisted Google hosts only, no
  redirects) and `GoogleApiError` (status and short reason, never the response body).
- `gmail_client.py`: `GmailClient` with drafts, send, message get/list/modify/trash/untrash and label list/create.
  Each call names the scopes that permit it. A `401` refreshes the token once; `429` and (for idempotent calls)
  `5xx` retry with bounded backoff. Send and create are never retried after a server error.

Usage: `GmailClient(AccessTokenProvider(creds, transport), transport)` with `transport = UrllibTransport()`.
