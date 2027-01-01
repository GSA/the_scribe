"""Fail-closed scope checks, run before any network call."""

from __future__ import annotations

import re
from collections.abc import Iterable

from scribe.constants import ALLOWLIST_WILDCARD, CONFLUENCE_CONNECTOR, EMAIL_CONNECTOR, GMAIL_CONNECTOR, JIRA_CONNECTOR
from scribe.errors import PolicyRefusal
from scribe.profiles import CONFLUENCE_SPACE_RE, DOMAIN_RE, Profile

_JIRA_TARGET_RE = re.compile(r"([A-Z][A-Z0-9_]*)(?:-[0-9]+)?")
_ADDRESS_RE = re.compile(r"([A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+)@([A-Za-z0-9.-]+)")


def _allows(allowlist: frozenset[str], value: str) -> bool:
    return value in allowlist or ALLOWLIST_WILDCARD in allowlist


class Policy:
    """Checks targets against one profile. Anything not explicitly allowed is refused."""

    def __init__(self, profile: Profile) -> None:
        self.profile = profile

    def check_jira_target(self, target: str) -> str:
        """Accept an issue key (`DEMO-12`) or project key (`DEMO`) in an allowed project; return the project."""
        match = _JIRA_TARGET_RE.fullmatch(target) if isinstance(target, str) else None
        if not match:
            raise PolicyRefusal(f"Not a Jira issue or project key: {target!r}")
        project = match.group(1)
        if not _allows(self.profile.jira_allow_projects, project):
            raise PolicyRefusal(f"Jira project {project!r} is not allowlisted in profile {self.profile.name!r}")
        return project

    def check_confluence_space(self, space: str) -> str:
        if not isinstance(space, str) or not CONFLUENCE_SPACE_RE.fullmatch(space):
            raise PolicyRefusal(f"Not a Confluence space key: {space!r}")
        if not _allows(self.profile.confluence_allow_spaces, space):
            raise PolicyRefusal(f"Confluence space {space!r} is not allowlisted in profile {self.profile.name!r}")
        return space

    def check_email_recipients(self, recipients: Iterable[str]) -> list[str]:
        """Require every recipient to be a bare address at an allowlisted domain; one violation refuses all."""
        cleaned: list[str] = []
        for recipient in recipients:
            match = _ADDRESS_RE.fullmatch(recipient) if isinstance(recipient, str) else None
            if not match:
                raise PolicyRefusal(f"Not a bare email address: {recipient!r}")
            domain = match.group(2).lower()
            if not DOMAIN_RE.fullmatch(domain):
                raise PolicyRefusal(f"Not a valid recipient domain: {domain!r}")
            if not _allows(self.profile.email_allow_recipient_domains, domain):
                raise PolicyRefusal(f"Recipient domain {domain!r} is not allowlisted in profile {self.profile.name!r}")
            cleaned.append(f"{match.group(1)}@{domain}")
        if not cleaned:
            raise PolicyRefusal("No recipients given")
        return cleaned

    def allows_cui_to(self, recipients: Iterable[str]) -> bool:
        """True only when every recipient is at a domain listed in `email.allow_cui_recipient_domains` (exact match)."""
        domains = self.profile.email_allow_cui_recipient_domains
        seen = list(recipients)
        for recipient in seen:
            match = _ADDRESS_RE.fullmatch(recipient) if isinstance(recipient, str) else None
            if not match or match.group(2).lower() not in domains:
                return False
        return bool(seen)

    def check_gmail_labels(self, labels: Iterable[str]) -> list[str]:
        """Refuse any action that touches a protected label."""
        seen = list(labels)
        for label in seen:
            if not isinstance(label, str) or label.casefold() in self.profile.gmail_protected_labels:
                raise PolicyRefusal(f"Gmail label {label!r} is protected in profile {self.profile.name!r}")
        return seen

    def check(self, connector: str, targets: Iterable[str]) -> None:
        """Dispatch a connector's target list to its check (used by the `check` command)."""
        items = list(targets)
        if not items:
            raise PolicyRefusal(f"No {connector} targets to check")
        if connector == JIRA_CONNECTOR:
            for item in items:
                self.check_jira_target(item)
        elif connector == CONFLUENCE_CONNECTOR:
            for item in items:
                self.check_confluence_space(item)
        elif connector == EMAIL_CONNECTOR:
            self.check_email_recipients(items)
        elif connector == GMAIL_CONNECTOR:
            self.check_gmail_labels(items)
        else:
            raise PolicyRefusal(f"Unknown connector: {connector!r}")
