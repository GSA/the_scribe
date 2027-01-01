"""Write a credentials file safely: private directory, 0600 file, no symlinks, confirmation before replacing."""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from scribe.errors import ConfigError


def _check_directory(directory: Path) -> None:
    try:
        st = directory.lstat()
    except FileNotFoundError:
        directory.mkdir(parents=True, mode=0o700)
        return
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise ConfigError(f"Refusing symlinked or non-directory parent: {directory}")
    if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise ConfigError(f"{directory} must have 0700 permissions (run: chmod 700 {directory})")


def write_credentials_file(
    path: Path | str,
    payload: Mapping[str, Any],
    *,
    confirm_replace: Callable[[Path], bool],
) -> Path:
    """Atomically write `payload` as JSON to `path` (0600). Returns the absolute path.

    An existing file is replaced only when `confirm_replace` returns true; a symlink or non-regular file is
    refused outright. The parent directory is created 0700 and is never loosened or tightened silently.
    """
    target = Path(os.path.abspath(os.fspath(Path(path).expanduser())))
    _check_directory(target.parent)
    try:
        existing = target.lstat()
    except FileNotFoundError:
        existing = None
    if existing is not None:
        if not stat.S_ISREG(existing.st_mode):
            raise ConfigError(f"Refusing symlinked or non-regular file: {target}")
        if not confirm_replace(target):
            raise ConfigError(f"Not replacing existing file: {target}")
    temp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    data = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    except OSError as exc:
        raise ConfigError(f"Cannot write {target}: {exc.strerror or type(exc).__name__}") from exc
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
    return target
