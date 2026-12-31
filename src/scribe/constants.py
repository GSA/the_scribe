"""Centralized names, schema identifiers, environment keys, and limits."""

APP_NAME = "the_scribe"
APP_SLUG = "scribe"
APP_VERSION = "0.1.0"

PROFILES_SCHEMA = "scribe.profiles/v1"
ACTION_SCHEMA = "scribe.action/v1"
PLAN_SCHEMA = "scribe.plan/v1"

# Connector identifiers (each writer connector owns one).
JIRA_CONNECTOR = "jira"
CONFLUENCE_CONNECTOR = "confluence"
EMAIL_CONNECTOR = "email"
GMAIL_CONNECTOR = "gmail"
CONNECTORS = (JIRA_CONNECTOR, CONFLUENCE_CONNECTOR, EMAIL_CONNECTOR, GMAIL_CONNECTOR)

# Jira writer: credentials, operations and limits.
ENV_JIRA_CREDENTIALS = "SCRIBE_JIRA_CREDENTIALS"
JIRA_CREDENTIALS_FILENAME = "jira-credentials.local.json"
JIRA_CREDENTIALS_SCHEMA = "scribe.jira-credentials/v1"
JIRA_DEFAULT_API_PREFIX = "/rest/api/2"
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
        "cookie",
        "bearer",
    }
)
# A forbidden word is allowed when the key names a digest or size of it (e.g. `body_sha256`, `content_length`).
METADATA_DERIVED_SUFFIXES = frozenset({"sha256", "digest", "hash", "length", "len", "size", "bytes", "count"})
