"""Owner-only file helpers: 0700 directories, 0600 files, no symlinks."""

from __future__ import annotations

import os
import stat
from pathlib import Path

from scribe.errors import ScribeError


def ensure_private_dir(path: Path | str, *, error_cls: type[ScribeError] = ScribeError) -> Path:
    """Create `path` (and parents) and force the leaf to 0700; refuse a symlinked leaf."""
    target = Path(os.path.abspath(os.fspath(Path(path).expanduser())))
    if target.is_symlink():
        raise error_cls(f"Refusing symlinked directory: {target}")
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not target.is_dir():
        raise error_cls(f"Not a directory: {target}")
    os.chmod(target, 0o700)
    return target


def check_private_regular(st: os.stat_result, path: Path | str, *, error_cls: type[ScribeError]) -> None:
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise error_cls(f"Refusing non-regular or symlinked file: {path}")
    if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise error_cls(f"{path} must have 0600 permissions (run: chmod 600 {path})")


def read_private_text(path: Path | str, *, error_cls: type[ScribeError] = ScribeError) -> str:
    """Read an owner-only regular non-symlink file as UTF-8."""
    target = Path(path).expanduser()
    try:
        before = target.stat(follow_symlinks=False)
    except FileNotFoundError as exc:
        raise error_cls(f"File does not exist: {target}") from exc
    except OSError as exc:
        raise error_cls(f"Cannot stat {target}: {exc}") from exc
    check_private_regular(before, target, error_cls=error_cls)
    try:
        fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        raise error_cls(f"Cannot read {target}: {exc}") from exc
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise error_cls(f"{target} is not valid UTF-8") from exc
