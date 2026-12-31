"""Shared synthetic fixtures. Everything here is fictional (RFC 2606 domains, made-up keys)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any

from scribe.constants import PROFILES_SCHEMA

SYNTHETIC_PROFILE: dict[str, Any] = {
    "jira": {"allow_projects": ["DEMO", "SAMPLE"]},
    "confluence": {"allow_spaces": ["DOCS", "~sandbox"]},
    "email": {"allow_recipient_domains": ["example.org", "example.net"]},
    "gmail": {"protected_labels": ["Keep-Forever", "INBOX"]},
}


def profiles_payload(**profiles: Any) -> dict[str, Any]:
    return {"schema": PROFILES_SCHEMA, "profiles": profiles or {"synthetic": SYNTHETIC_PROFILE}}


class TempDirTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)

    def write_profiles(self, payload: dict[str, Any] | None = None, mode: int = 0o600) -> Path:
        path = self.base / "profiles.local.json"
        path.write_text(json.dumps(payload or profiles_payload()), encoding="utf-8")
        os.chmod(path, mode)
        return path
