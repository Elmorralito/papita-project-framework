from __future__ import annotations

import datetime as dt
import json
import os
import secrets
import stat
from pathlib import Path
from typing import Any

import pytest

from papita.mcp import GENESIS_HASH, AuditChainError, AuditLog, verify_chain
from papita.mcp import _fs as fs_mod
from papita.mcp import audit as audit_mod
from papita.mcp.audit import entry_hash


def _log(tmp_path: Path, **kwargs: Any) -> AuditLog:
    fixed = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    return AuditLog(tmp_path / "logs" / "audit.jsonl", clock=lambda: fixed, fsync=False, **kwargs)


def _append(log: AuditLog, n: int = 3, **overrides: Any) -> list[dict[str, Any]]:
    entries = []
    for i in range(n):
        fields: dict[str, Any] = {
            "actor": "user@example.com",
            "tool": "delete_volume",
            "tool_class": "destructive",
            "args": {"target": f"vol-{i}"},
            "outcome": "ok",
        }
        fields.update(overrides)
        entries.append(log.append(**fields))
    return entries


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines(keepends=True)


class TestAppend:
    def test_chain_and_permissions(self, tmp_path: Path) -> None:
        log = _log(tmp_path)
        entries = _append(log)
        assert entries[0]["prev_hash"] == GENESIS_HASH
        assert entries[1]["prev_hash"] == entries[0]["hash"]
        assert entries[2]["prev_hash"] == entries[1]["hash"]
        assert all(e["hash"] == entry_hash(e) for e in entries)
        assert entries[0]["ts"] == "2026-01-01T00:00:00+00:00"
        assert stat.S_IMODE(log.path.stat().st_mode) == 0o600
        assert stat.S_IMODE(log.path.parent.stat().st_mode) == 0o700
        assert [json.loads(line) for line in _lines(log.path)] == entries
        assert verify_chain(log.path, expected_last_hash=entries[-1]["hash"])

    def test_opens_append_only_without_following_symlinks(self) -> None:
        assert audit_mod._OPEN_FLAGS & os.O_APPEND
        assert audit_mod._OPEN_FLAGS & getattr(os, "O_NOFOLLOW", 0) == getattr(os, "O_NOFOLLOW", 0)

    def test_symlinked_log_is_refused(self, tmp_path: Path) -> None:
        target = tmp_path / "elsewhere.jsonl"
        target.write_text("")
        link = tmp_path / "audit.jsonl"
        link.symlink_to(target)
        with pytest.raises(OSError):
            AuditLog(link, fsync=False).append(actor="a", tool="t", tool_class="write", args={}, outcome="ok")

    @pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX ownership checks")
    @pytest.mark.parametrize(
        ("mode", "allowed"), [(0o750, True), (0o755, True), (0o770, False), (0o702, False)]
    )
    def test_directory_must_not_be_group_or_world_writable(
        self, tmp_path: Path, mode: int, allowed: bool
    ) -> None:
        directory = tmp_path / "logs"
        directory.mkdir()
        directory.chmod(mode)
        log = _log(tmp_path)
        if allowed:
            _append(log, n=1)
            return
        with pytest.raises(PermissionError, match="group/other"):
            _append(log, n=1)
        assert not log.path.exists()

    @pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX ownership checks")
    def test_foreign_owned_directory_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(fs_mod.os, "geteuid", lambda: os.stat(tmp_path).st_uid + 1)
        with pytest.raises(PermissionError, match="not owned"):
            _append(_log(tmp_path), n=1)

    def test_secrets_are_redacted(self, tmp_path: Path) -> None:
        log = _log(tmp_path)
        token = secrets.token_urlsafe(16)
        entry = log.append(
            actor="a",
            tool="t",
            tool_class="write",
            args={"api_token": token, "note": f"Bearer {token}"},
            outcome="ok",
            detail={"password": token},
        )
        assert entry["args"]["api_token"] == "[REDACTED]"
        assert entry["detail"] == {"password": "[REDACTED]"}
        assert token not in log.path.read_text(encoding="utf-8")

    def test_fsync_and_large_entries(self, tmp_path: Path) -> None:
        log = AuditLog(tmp_path / "audit.jsonl")
        big = "x" * 10_000
        _append(log, 3, args={"blob": big})
        assert verify_chain(log.path)

    def test_corrupt_tail_blocks_appends(self, tmp_path: Path) -> None:
        log = _log(tmp_path)
        _append(log, 2)
        with log.path.open("a", encoding="utf-8") as handle:
            handle.write('{"partial": ')
        with pytest.raises(AuditChainError):
            _append(log, 1)

    @pytest.mark.parametrize("last", ["not json\n", '{"hash": "abc"}\n', "[1]\n"])
    def test_invalid_last_line_blocks_appends(self, tmp_path: Path, last: str) -> None:
        log = _log(tmp_path)
        _append(log, 1)
        with log.path.open("a", encoding="utf-8") as handle:
            handle.write(last)
        with pytest.raises(AuditChainError):
            _append(log, 1)


class TestVerifyChain:
    def test_edit_is_detected_with_line_number(self, tmp_path: Path) -> None:
        log = _log(tmp_path)
        _append(log)
        lines = _lines(log.path)
        lines[1] = lines[1].replace("vol-1", "vol-9")
        log.path.write_text("".join(lines), encoding="utf-8")
        assert verify_chain(log.path) is False
        with pytest.raises(AuditChainError) as info:
            verify_chain(log.path, raise_on_error=True)
        assert info.value.line == 2
        assert info.value.details == {"line": 2}

    def test_deletion_is_detected(self, tmp_path: Path) -> None:
        log = _log(tmp_path)
        _append(log)
        lines = _lines(log.path)
        log.path.write_text(lines[0] + lines[2], encoding="utf-8")
        with pytest.raises(AuditChainError) as info:
            verify_chain(log.path, raise_on_error=True)
        assert info.value.line == 2
        log.path.write_text(lines[1] + lines[2], encoding="utf-8")
        assert verify_chain(log.path) is False

    def test_rehashed_edit_breaks_the_next_link(self, tmp_path: Path) -> None:
        log = _log(tmp_path)
        _append(log)
        lines = _lines(log.path)
        entry = json.loads(lines[0])
        entry["actor"] = "intruder"
        entry["hash"] = entry_hash(entry)
        lines[0] = json.dumps(entry) + "\n"
        log.path.write_text("".join(lines), encoding="utf-8")
        with pytest.raises(AuditChainError) as info:
            verify_chain(log.path, raise_on_error=True)
        assert info.value.line == 2

    def test_truncation_needs_anchor(self, tmp_path: Path) -> None:
        log = _log(tmp_path)
        entries = _append(log)
        lines = _lines(log.path)
        log.path.write_text("".join(lines[:2]), encoding="utf-8")
        assert verify_chain(log.path) is True
        assert verify_chain(log.path, expected_last_hash=entries[-1]["hash"]) is False

    def test_missing_empty_and_incomplete(self, tmp_path: Path) -> None:
        assert verify_chain(tmp_path / "nope.jsonl") is False
        empty = tmp_path / "empty.jsonl"
        empty.write_text("")
        assert verify_chain(empty) is True
        log = _log(tmp_path)
        _append(log, 1)
        log.path.write_text(log.path.read_text().rstrip("\n"), encoding="utf-8")
        assert verify_chain(log.path) is False

    @pytest.mark.parametrize(
        "line",
        ["not json\n", "[1]\n", '{"hash": "x"}\n'],
    )
    def test_malformed_lines(self, tmp_path: Path, line: str) -> None:
        path = tmp_path / "audit.jsonl"
        path.write_text(line)
        assert verify_chain(path) is False

    def test_malformed_hash_field(self, tmp_path: Path) -> None:
        log = _log(tmp_path)
        _append(log, 1)
        entry = json.loads(log.path.read_text())
        entry["hash"] = "XYZ"
        log.path.write_text(json.dumps(entry) + "\n")
        with pytest.raises(AuditChainError, match="malformed hash"):
            verify_chain(log.path, raise_on_error=True)
