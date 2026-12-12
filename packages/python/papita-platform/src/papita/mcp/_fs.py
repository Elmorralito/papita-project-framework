"""Private-directory helpers shared by the plan, nonce and audit stores."""

from __future__ import annotations

import os
import stat
from pathlib import Path

NO_GROUP_OTHER_ACCESS = 0o077
"""Mode bits refused on directories that hold plans or nonces."""
NO_GROUP_OTHER_WRITE = 0o022
"""Mode bits refused on directories that hold the audit log."""


def _make_private_dirs(path: Path) -> None:
    """Create ``path`` and any missing parents with mode ``0o700``, leaving existing ones untouched."""
    missing: list[Path] = []
    current = path
    while not os.path.lexists(current) and current.parent != current:
        missing.append(current)
        current = current.parent
    for directory in reversed(missing):
        try:
            os.mkdir(directory, 0o700)
        except FileExistsError:
            continue
        os.chmod(directory, 0o700)


def _check_ancestors(directory: str, uid: int) -> None:
    """Walk the resolved ``directory`` up to the root, refusing any ancestor another user could replace."""
    current = directory
    while True:
        info = os.lstat(current)
        if not stat.S_ISDIR(info.st_mode):
            raise PermissionError(f"ancestor {current!r} is not a directory")
        if info.st_uid not in (0, uid):
            raise PermissionError(f"ancestor directory {current!r} is not owned by root or the current user")
        if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH) and not info.st_mode & stat.S_ISVTX:
            raise PermissionError(
                f"ancestor directory {current!r} is group/other-writable without the sticky bit"
            )
        parent = os.path.dirname(current)
        if parent == current:
            return
        current = parent


def ensure_private_dir(path: Path, *, forbidden_mode: int = NO_GROUP_OTHER_ACCESS) -> None:
    """Create ``path`` (mode ``0o700``) and fail closed if it is not private to this user.

    Missing parents are created with mode ``0o700`` too, whatever the umask; existing
    directories are never modified, so their owner and mode are verified afterwards.
    ``path`` itself must not be a symlink and must be owned by the effective user. Every
    ancestor of its resolved parent, up to the filesystem root, must be a directory owned
    by root or the effective user and must not be group- or world-writable unless it has
    the sticky bit (like ``/tmp``), since otherwise another user could swap the directory
    out. The ownership and mode checks are skipped where ``os.geteuid`` does not exist
    (non-POSIX platforms).

    Args:
        path: Directory to create or verify.
        forbidden_mode: Permission bits that must not be set on ``path``.

    Raises:
        PermissionError: The directory is a symlink, is owned by another user, has
            forbidden bits, or has an ancestor another user could replace.
        FileExistsError: ``path`` exists and is not a directory.
        OSError: The directory cannot be created or inspected.
    """
    path = path.absolute()
    _make_private_dirs(path)
    if not path.is_dir():
        raise FileExistsError(f"{path.name!r} exists and is not a directory")
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None:  # pragma: no cover - non-POSIX
        return
    uid = geteuid()
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode):
        raise PermissionError(f"directory {path.name!r} is a symlink")
    _check_ancestors(os.path.realpath(path.parent), uid)
    if info.st_uid != uid:
        raise PermissionError(f"directory {path.name!r} is not owned by the current user")
    if stat.S_IMODE(info.st_mode) & forbidden_mode:
        raise PermissionError(
            f"directory {path.name!r} is accessible by group/other (mode "
            f"{stat.S_IMODE(info.st_mode):o}); restrict it with chmod 700"
        )


def fsync_dir(path: Path) -> None:
    """Flush directory metadata (a newly created entry) to disk where supported.

    Args:
        path: Directory to flush.
    """
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:  # pragma: no cover - platforms that cannot open directories
        return
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
