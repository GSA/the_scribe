"""Error types shared across the package."""


class ScribeError(RuntimeError):
    """Base class for operator-facing failures."""


class ConfigError(ScribeError):
    """Invalid or unsafe configuration, profile, or file permissions."""


class PolicyRefusal(ScribeError):
    """A target is outside the profile allowlists or touches a protected resource."""


class LedgerError(ScribeError):
    """The audit ledger is unsafe, unwritable, or malformed."""


class GateError(ScribeError):
    """An invalid plan or gate invocation."""
