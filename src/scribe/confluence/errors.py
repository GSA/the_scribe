"""Confluence connector errors."""

from scribe.errors import ScribeError


class ConfluenceError(ScribeError):
    """An invalid request, unusable input, or an upstream failure."""


class VersionConflict(ConfluenceError):
    """The page changed since it was read, so the write was refused."""
