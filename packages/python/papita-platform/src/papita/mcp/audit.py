"""Append-only, hash-chained JSONL audit log (POSIX).

Each line is a canonical JSON object::

    {"actor", "args", "detail", "hash", "outcome", "prev_hash", "tool", "tool_class", "ts"}

``hash`` is the SHA-256 of the canonical JSON of every other field, and ``prev_hash`` is the
previous line's ``hash`` (64 zeros for the first line), so editing or deleting a line breaks
the chain. Truncating the tail is only detectable against an externally anchored hash; pass
it to :func:`verify_chain` as ``expected_last_hash``.

Writes fail closed: any I/O problem or a corrupt tail raises instead of silently restarting
the chain. Files are opened with ``O_APPEND | O_NOFOLLOW`` and mode ``0o600``, and appends
are serialized across processes with ``flock``. The log's directory must be owned by the
current user and not writable by group/other, otherwise appends raise :class:`PermissionError`.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

from papita.mcp._canonical import canonical_json, sha256_hex, to_jsonable
from papita.mcp._fs import NO_GROUP_OTHER_WRITE, ensure_private_dir
from papita.mcp.errors import AuditChainError
from papita.mcp.redaction import redact

GENESIS_HASH = "0" * 64
ENTRY_FIELDS = frozenset(
    {"ts", "actor", "tool", "tool_class", "args", "outcome", "detail", "prev_hash", "hash"}
)
_HASH = re.compile(r"^[0-9a-f]{64}$")
_TAIL_CHUNK = 4096
_OPEN_FLAGS = (
    os.O_RDWR | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
)


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def entry_hash(entry: Mapping[str, Any]) -> str:
    """Hash of an entry: SHA-256 over the canonical JSON of every field except ``hash``."""
    return sha256_hex(canonical_json({k: v for k, v in entry.items() if k != "hash"}))


def _check_entry(raw: bytes, line_no: int, prev: str) -> dict[str, Any]:
    try:
        entry = json.loads(raw)
    except ValueError as exc:
        raise AuditChainError(line_no, "not valid JSON") from exc
    if not isinstance(entry, dict) or set(entry) != ENTRY_FIELDS:
        raise AuditChainError(line_no, "unexpected fields")
    stored = entry["hash"]
    if not isinstance(stored, str) or not _HASH.fullmatch(stored):
        raise AuditChainError(line_no, "malformed hash")
    if entry["prev_hash"] != prev:
        raise AuditChainError(line_no, "prev_hash does not match the previous entry")
    if entry_hash(entry) != stored:
        raise AuditChainError(line_no, "hash does not match the entry contents")
    return entry


class AuditLog:
    """Append-only audit trail for tool invocations."""

    def __init__(
        self,
        path: str | Path,
        *,
        clock: Callable[[], dt.datetime] = _utc_now,
        fsync: bool = True,
    ) -> None:
        self._path = Path(path)
        self._clock = clock
        self._fsync = fsync
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        """Location of the JSONL file."""
        return self._path

    def append(
        self,
        *,
        actor: str,
        tool: str,
        tool_class: str,
        args: Mapping[str, Any],
        outcome: str,
        detail: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Append one entry (``args`` and ``detail`` are redacted) and return it.

        Raises:
            AuditChainError: If the current last line is corrupt.
            PermissionError: If the directory is not private to the current user.
            OSError: If the file cannot be opened or written.
        """
        body: dict[str, Any] = {
            "actor": str(actor),
            "tool": str(tool),
            "tool_class": str(tool_class),
            "args": redact(to_jsonable(dict(args))),
            "outcome": str(outcome),
            "detail": redact(to_jsonable(dict(detail or {}))),
        }
        if fcntl is None:  # pragma: no cover - Windows
            raise RuntimeError(
                "AuditLog needs POSIX file locking (fcntl); it is unavailable on this platform"
            )
        ensure_private_dir(self._path.parent, forbidden_mode=NO_GROUP_OTHER_WRITE)
        with self._lock:
            fd = os.open(self._path, _OPEN_FLAGS, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                try:
                    entry = {**body, "ts": self._clock().isoformat(), "prev_hash": self._last_hash(fd)}
                    entry["hash"] = entry_hash(entry)
                    data = (canonical_json(entry) + "\n").encode("utf-8")
                    view = memoryview(data)
                    while view:
                        written = os.write(fd, view)
                        view = view[written:]
                    if self._fsync:
                        os.fsync(fd)
                finally:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)
        return entry

    @staticmethod
    def _last_hash(fd: int) -> str:
        """Hash of the last entry, verified; GENESIS for an empty file."""
        size = os.fstat(fd).st_size
        if size == 0:
            return GENESIS_HASH
        buf = b""
        pos = size
        while pos > 0:
            step = min(_TAIL_CHUNK, pos)
            pos -= step
            buf = os.pread(fd, step, pos) + buf
            if b"\n" in buf[:-1]:
                break
        if not buf.endswith(b"\n"):
            raise AuditChainError(-1, "the last line is incomplete")
        last = buf[:-1].rsplit(b"\n", 1)[-1]
        try:
            entry = json.loads(last)
        except ValueError as exc:
            raise AuditChainError(-1, "the last line is not valid JSON") from exc
        stored = entry.get("hash") if isinstance(entry, dict) else None
        if not isinstance(stored, str) or not _HASH.fullmatch(stored) or entry_hash(entry) != stored:
            raise AuditChainError(-1, "the last entry hash is invalid")
        return stored


def verify_chain(
    path: str | Path,
    *,
    expected_last_hash: str | None = None,
    raise_on_error: bool = False,
) -> bool:
    """Verify the whole chain; ``True`` when intact.

    A missing file is a failure (deleting the log must not look like a clean history);
    an empty file is intact. With ``raise_on_error=True`` the first problem raises
    :class:`AuditChainError` carrying the 1-based line number instead of returning ``False``.
    """
    try:
        _verify(Path(path), expected_last_hash)
    except AuditChainError:
        if raise_on_error:
            raise
        return False
    return True


def _verify(path: Path, expected_last_hash: str | None) -> None:
    prev = GENESIS_HASH
    line_no = 0
    try:
        handle = path.open("rb")
    except FileNotFoundError as exc:
        raise AuditChainError(0, "the audit log does not exist") from exc
    with handle:
        for line_no, raw in enumerate(handle, start=1):
            if not raw.endswith(b"\n"):
                raise AuditChainError(line_no, "the line is incomplete")
            prev = _check_entry(raw, line_no, prev)["hash"]
    if expected_last_hash is not None and prev != expected_last_hash:
        raise AuditChainError(line_no, "the last hash does not match the anchored hash")
