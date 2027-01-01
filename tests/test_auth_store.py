from __future__ import annotations

import json
import os
import stat

from support import TempDirTestCase

from scribe.auth_store import write_credentials_file
from scribe.errors import ConfigError


class WriteCredentialsFileTests(TempDirTestCase):
    def test_creates_private_directory_and_file(self) -> None:
        target = self.base / "new" / "creds.json"
        write_credentials_file(target, {"a": 1}, confirm_replace=lambda _p: False)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(target.parent.stat().st_mode), 0o700)
        self.assertEqual(json.loads(target.read_text()), {"a": 1})
        self.assertEqual(os.listdir(target.parent), ["creds.json"])

    def test_replace_needs_confirmation(self) -> None:
        target = self.base / "creds.json"
        write_credentials_file(target, {"a": 1}, confirm_replace=lambda _p: False)
        with self.assertRaises(ConfigError):
            write_credentials_file(target, {"a": 2}, confirm_replace=lambda _p: False)
        self.assertEqual(json.loads(target.read_text()), {"a": 1})
        write_credentials_file(target, {"a": 2}, confirm_replace=lambda _p: True)
        self.assertEqual(json.loads(target.read_text()), {"a": 2})

    def test_refuses_symlinked_file_and_symlinked_or_loose_directory(self) -> None:
        real = self.base / "real.json"
        real.write_text("{}")
        link = self.base / "link.json"
        link.symlink_to(real)
        with self.assertRaises(ConfigError):
            write_credentials_file(link, {"a": 1}, confirm_replace=lambda _p: True)
        self.assertEqual(real.read_text(), "{}")
        linked_dir = self.base / "linked"
        linked_dir.symlink_to(self.base)
        with self.assertRaises(ConfigError):
            write_credentials_file(linked_dir / "c.json", {"a": 1}, confirm_replace=lambda _p: True)
        loose = self.base / "loose"
        loose.mkdir(mode=0o755)
        loose.chmod(0o755)
        with self.assertRaises(ConfigError):
            write_credentials_file(loose / "c.json", {"a": 1}, confirm_replace=lambda _p: True)
