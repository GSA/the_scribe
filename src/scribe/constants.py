"""Centralized names, schema identifiers, environment keys, and limits."""

APP_NAME = "the_scribe"
APP_SLUG = "scribe"
APP_VERSION = "0.1.0"

PROFILES_SCHEMA = "scribe.profiles/v1"
# Explicit profile allowlist entry that permits any valid target of that kind.
ALLOWLIST_WILDCARD = "*"
ACTION_SCHEMA = "scribe.action/v1"
PLAN_SCHEMA = "scribe.plan/v1"

# Connector identifiers (each writer connector owns one).
JIRA_CONNECTOR = "jira"
CONFLUENCE_CONNECTOR = "confluence"
EMAIL_CONNECTOR = "email"
GMAIL_CONNECTOR = "gmail"
CONNECTORS = (JIRA_CONNECTOR, CONFLUENCE_CONNECTOR, EMAIL_CONNECTOR, GMAIL_CONNECTOR)

# Confluence writer: its own write credentials file (never the Collector's), size caps and preview bounds.
ENV_CONFLUENCE_CREDENTIALS = "SCRIBE_CONFLUENCE_CREDENTIALS"
CONFLUENCE_CREDENTIALS_FILENAME = "confluence.credentials.local.json"
CONFLUENCE_MAX_BODY_BYTES = 1024 * 1024
CONFLUENCE_MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
CONFLUENCE_HTTP_TIMEOUT_SECONDS = 30
CONFLUENCE_DIFF_MAX_LINES = 60

# Jira writer: credentials, operations and limits.
ENV_JIRA_CREDENTIALS = "SCRIBE_JIRA_CREDENTIALS"
JIRA_CREDENTIALS_FILENAME = "jira-credentials.local.json"
JIRA_CREDENTIALS_SCHEMA = "scribe.jira-credentials/v1"
JIRA_DEFAULT_API_PREFIX = "/rest/api/2"
JIRA_DEPLOYMENT_SERVER = "server"
JIRA_DEPLOYMENT_CLOUD = "cloud"
JIRA_DEPLOYMENTS = (JIRA_DEPLOYMENT_SERVER, JIRA_DEPLOYMENT_CLOUD)
JIRA_HTTP_TIMEOUT_SECONDS = 30
JIRA_RESPONSE_MAX_BYTES = 8 * 1024 * 1024
JIRA_SUMMARY_MAX_CHARS = 255
JIRA_TEXT_MAX_CHARS = 32767
JIRA_INPUT_FILE_MAX_BYTES = 1024 * 1024
JIRA_FILENAME_MAX_CHARS = 200
JIRA_IDEMPOTENCY_KEY_MAX = 128
JIRA_ATTACHMENT_MAX_BYTES = 50 * 1024 * 1024
JIRA_COMMENT_SCAN_MAX = 500
JIRA_COMMENT_PAGE_SIZE = 100
JIRA_OP_COMMENT = "comment.create"
JIRA_OP_CREATE = "issue.create"
JIRA_OP_UPDATE = "issue.update"
JIRA_OP_TRANSITION = "issue.transition"
JIRA_OP_ATTACH = "attachment.add"
JIRA_IDEMPOTENCY_COMMENT_MARKER = "scribe-key:"
JIRA_IDEMPOTENCY_LABEL_PREFIX = "scribe-idem-"

# Ledger statuses. The gate writes `applied` and `failed`; `dry-run` is for callers that opt in to recording a plan.
STATUS_DRY_RUN = "dry-run"
STATUS_APPLIED = "applied"
STATUS_FAILED = "failed"
LEDGER_STATUSES = frozenset({STATUS_DRY_RUN, STATUS_APPLIED, STATUS_FAILED})

# Plan-only statuses reported to the operator (never written as applied).
STATUS_PLANNED = "planned"
STATUS_SKIPPED = "skipped"
STATUS_REFUSED = "refused"

MODE_DRY_RUN = "dry-run"
MODE_APPLY = "apply"

# Configuration and state locations (separate from the Collector's read-only configuration).
ENV_CONFIG_DIR = "SCRIBE_CONFIG_DIR"
ENV_STATE_DIR = "SCRIBE_STATE_DIR"
ENV_PROFILES_CONFIG = "SCRIBE_PROFILES_CONFIG"
ENV_PROFILE = "SCRIBE_PROFILE"
ENV_ACTOR = "SCRIBE_ACTOR"
PROFILES_FILENAME = "profiles.local.json"
LEDGER_FILENAME = "actions.jsonl"

# Exit codes.
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_REFUSED = 3
EXIT_CONFLICT = 4  # the target changed since it was read (optimistic lock)

# Ledger and plan metadata hygiene: no bodies, no secrets, bounded strings.
METADATA_MAX_STRING = 256
METADATA_MAX_DEPTH = 4
METADATA_MAX_ITEMS = 100
METADATA_FORBIDDEN_WORDS = frozenset(
    {
        "body",
        "content",
        "text",
        "html",
        "raw",
        "snippet",
        "token",
        "secret",
        "password",
        "passwd",
        "authorization",
        "credential",
        "credentials",
        "apikey",
        "accesskey",
        "privatekey",
        "cookie",
        "bearer",
    }
)
# A forbidden word is allowed when the key names a digest or size of it (e.g. `body_sha256`, `content_length`).
METADATA_DERIVED_SUFFIXES = frozenset({"sha256", "digest", "hash", "length", "len", "size", "bytes", "count"})
CONFLUENCE_CREDENTIALS_SCHEMA = "scribe.confluence-credentials/v1"
CONFLUENCE_RESPONSE_MAX_BYTES = 16 * 1024 * 1024
CONFLUENCE_FORMATS = ("markdown", "storage")


# Gmail cleanup engine (the_scribe#4mv2).
GMAIL_RULES_SCHEMA = "scribe.gmail-rules/v1"
ENV_GMAIL_RULES = "SCRIBE_GMAIL_RULES"
GMAIL_RULES_FILENAME = "gmail-cleanup-rules.json"
GMAIL_ACTIONS = ("archive", "label", "mark-read", "trash")  # no permanent delete in the MVP
GMAIL_MAX_BATCH_DEFAULT = 100
GMAIL_MAX_BATCH_CEILING = 500
GMAIL_MIN_AGE_CEILING_DAYS = 3650
GMAIL_QUERY_MAX = 512
GMAIL_UNDO_CHUNK = METADATA_MAX_ITEMS  # message IDs per ledger record, bounded by the ledger's item limit
# Always excluded from cleanup, in addition to the profile's `gmail.protected_labels` (system labels: name casefold).
GMAIL_BATCH_MODIFY_MAX = 1000  # Gmail's ceiling for `ids` in one batchModify call
GMAIL_BUILTIN_PROTECTED = frozenset({"starred", "important", "draft", "sent"})

# Google write access (Gmail REST). Credentials are a separate 0600 file, never the Collector's read-only token.
GOOGLE_CREDENTIALS_SCHEMA = "scribe.google-credentials/v1"
ENV_GOOGLE_CREDENTIALS = "SCRIBE_GOOGLE_CREDENTIALS"
GOOGLE_CREDENTIALS_FILENAME = "google-write.local.json"
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"
GMAIL_API_BASE = "https://gmail.googleapis.com"
GOOGLE_ALLOWED_HOSTS = frozenset({"oauth2.googleapis.com", "gmail.googleapis.com"})
GMAIL_SCOPE_COMPOSE = "https://www.googleapis.com/auth/gmail.compose"
GMAIL_SCOPE_SEND = "https://www.googleapis.com/auth/gmail.send"
GMAIL_SCOPE_MODIFY = "https://www.googleapis.com/auth/gmail.modify"
GMAIL_SCOPE_LABELS = "https://www.googleapis.com/auth/gmail.labels"
GMAIL_SCOPE_FULL = "https://mail.google.com/"
GOOGLE_WRITE_SCOPES = frozenset(
    {GMAIL_SCOPE_COMPOSE, GMAIL_SCOPE_SEND, GMAIL_SCOPE_MODIFY, GMAIL_SCOPE_LABELS, GMAIL_SCOPE_FULL}
)
GOOGLE_HTTP_TIMEOUT_SECONDS = 30
GOOGLE_MAX_ATTEMPTS = 3
GOOGLE_RETRY_AFTER_MAX_SECONDS = 30
GOOGLE_TOKEN_EXPIRY_SKEW_SECONDS = 60

# Email writer limits.
EMAIL_BODY_MAX_BYTES = 1024 * 1024
EMAIL_SUBJECT_MAX_CHARS = 998
EMAIL_OP_DRAFT = "draft.create"
EMAIL_OP_SEND = "message.send"


# Credential setup commands (`scribe auth ...`, the_scribe#t5h0).
AUTH_COMMAND = "auth"
GOOGLE_AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
GMAIL_PROFILE_URL = f"{GMAIL_API_BASE}/gmail/v1/users/me/profile"
GOOGLE_LOGIN_DEFAULT_SCOPES = (GMAIL_SCOPE_MODIFY,)  # covers drafts, send, labels and cleanup
GOOGLE_LOGIN_TIMEOUT_SECONDS = 300
GOOGLE_SCOPE_ALIASES = {
    "compose": GMAIL_SCOPE_COMPOSE,
    "send": GMAIL_SCOPE_SEND,
    "modify": GMAIL_SCOPE_MODIFY,
    "labels": GMAIL_SCOPE_LABELS,
    "full": GMAIL_SCOPE_FULL,
}
AUTH_ENV_FILE_MAX_BYTES = 256 * 1024
AUTH_SECRET_MAX_CHARS = 4096
# Keys read from an env file named with `--from-env-file`: `<PREFIX>_BASE_URL`, `<PREFIX>_EMAIL`, `<PREFIX>_API_TOKEN`.
AUTH_ENV_DEFAULT_PREFIX = {JIRA_CONNECTOR: "JIRA", CONFLUENCE_CONNECTOR: "CONFLUENCE"}
AUTH_ENV_SUFFIXES = {"base_url": "BASE_URL", "email": "EMAIL", "token": "API_TOKEN"}
