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

# Confluence writer: its own write credentials file (never the Collector's), size caps and preview bounds.
ENV_CONFLUENCE_CREDENTIALS = "SCRIBE_CONFLUENCE_CREDENTIALS"
CONFLUENCE_CREDENTIALS_FILENAME = "confluence.credentials.local.json"
CONFLUENCE_MAX_BODY_BYTES = 1024 * 1024
CONFLUENCE_MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
CONFLUENCE_HTTP_TIMEOUT_SECONDS = 30
CONFLUENCE_DIFF_MAX_LINES = 60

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
        "cookie",
        "bearer",
    }
)
# A forbidden word is allowed when the key names a digest or size of it (e.g. `body_sha256`, `content_length`).
METADATA_DERIVED_SUFFIXES = frozenset({"sha256", "digest", "hash", "length", "len", "size", "bytes", "count"})
CONFLUENCE_CREDENTIALS_SCHEMA = "scribe.confluence-credentials/v1"
CONFLUENCE_RESPONSE_MAX_BYTES = 16 * 1024 * 1024
CONFLUENCE_FORMATS = ("markdown", "storage")
