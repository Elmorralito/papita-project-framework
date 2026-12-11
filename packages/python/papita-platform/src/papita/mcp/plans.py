"""Immutable, digest-protected plans for the plan -> human approval -> apply flow.

An agent creates a plan describing exactly what a DESTRUCTIVE tool would do; a human
reviews it with :func:`papita.mcp.approval.approve_cli`; the apply tool then loads the plan,
verifies the grant and re-checks the precondition before acting.

Plan arguments are persisted verbatim (they are needed to apply), so never pass secrets as
tool arguments. Files are written with mode ``0o600`` in a ``0o700`` directory; a
pre-existing directory must be owned by the current user with no group/other access
(POSIX), otherwise :class:`PlanStore` raises :class:`PermissionError`.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any

from papita.mcp._canonical import canonical_json, sha256_hex
from papita.mcp._fs import ensure_private_dir
from papita.mcp.errors import (
    InvalidArgumentsError,
    PlanExpiredError,
    PlanNotFoundError,
    PlanTamperedError,
)
from papita.mcp.tools import TOOL_NAME_PATTERN

PLAN_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_FIELDS = frozenset({"id", "tool", "args", "precondition", "diff", "created_at", "expires_at", "digest"})
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, list | tuple):
        return tuple(_freeze(v) for v in value)
    return value


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _thaw(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_thaw(v) for v in value]
    return value


@dataclass(frozen=True, slots=True)
class Plan:
    """A proposed action. ``digest`` is the SHA-256 of the canonical JSON of every other field."""

    id: str
    tool: str
    args: Mapping[str, Any]
    precondition: str | None
    diff: tuple[str, ...]
    created_at: int
    expires_at: int
    digest: str

    def body(self) -> dict[str, Any]:
        """Every field except ``digest``, as plain JSON types."""
        return {
            "id": self.id,
            "tool": self.tool,
            "args": _thaw(self.args),
            "precondition": self.precondition,
            "diff": list(self.diff),
            "created_at": self.created_at,
            "expires_at": self.expires_at,
        }

    def to_dict(self) -> dict[str, Any]:
        """All fields as plain JSON types."""
        return {**self.body(), "digest": self.digest}

    def compute_digest(self) -> str:
        """Recompute the digest from the current field values."""
        return sha256_hex(canonical_json(self.body()))

    def verify(self) -> None:
        """Raise :class:`PlanTamperedError` if the digest does not match the fields."""
        if not _DIGEST.fullmatch(self.digest) or not secrets.compare_digest(
            self.compute_digest(), self.digest
        ):
            raise PlanTamperedError()

    def is_expired(self, now: float) -> bool:
        """True once ``now`` (epoch seconds) reaches ``expires_at``."""
        return now >= self.expires_at

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Plan:
        """Parse and verify a serialized plan."""
        if set(data) != _FIELDS:
            raise PlanTamperedError("the plan has unexpected fields")
        diff = data["diff"]
        args = data["args"]
        if not isinstance(diff, list) or not all(isinstance(line, str) for line in diff):
            raise PlanTamperedError("the plan diff is malformed")
        if not isinstance(args, dict):
            raise PlanTamperedError("the plan args are malformed")
        for key in ("created_at", "expires_at"):
            if not isinstance(data[key], int) or isinstance(data[key], bool):
                raise PlanTamperedError("the plan timestamps are malformed")
        plan = cls(
            id=str(data["id"]),
            tool=str(data["tool"]),
            args=_freeze(args),
            precondition=None if data["precondition"] is None else str(data["precondition"]),
            diff=tuple(diff),
            created_at=data["created_at"],
            expires_at=data["expires_at"],
            digest=str(data["digest"]),
        )
        plan.verify()
        return plan


class PlanStore:
    """Creates and loads plans, in memory or one JSON file per plan in ``directory``."""

    def __init__(
        self,
        directory: str | Path | None = None,
        *,
        default_ttl: timedelta = timedelta(minutes=15),
        max_ttl: timedelta = timedelta(hours=24),
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not timedelta(0) < default_ttl <= max_ttl:
            raise ValueError("default_ttl must be positive and not exceed max_ttl")
        self._dir = Path(directory) if directory is not None else None
        self._memory: dict[str, str] = {}
        self._lock = threading.Lock()
        self._default_ttl = default_ttl
        self._max_ttl = max_ttl
        self._clock = clock
        if self._dir is not None:
            ensure_private_dir(self._dir)

    def create(
        self,
        tool: str,
        args: Mapping[str, Any],
        *,
        diff: Sequence[str] | str,
        precondition: str | None = None,
        ttl: timedelta | None = None,
    ) -> Plan:
        """Persist a new plan.

        Args:
            tool: Name of the tool that will apply the plan.
            args: JSON-serializable arguments for the apply call.
            diff: Human-readable description of the change, one line per item.
            precondition: Opaque fingerprint of the target state (e.g. a config revision);
                the apply step must compare it with the live state.
            ttl: Lifetime, capped by ``max_ttl``.
        """
        if not TOOL_NAME_PATTERN.fullmatch(tool):
            raise InvalidArgumentsError("invalid tool name")
        lifetime = ttl or self._default_ttl
        if not timedelta(0) < lifetime <= self._max_ttl:
            raise InvalidArgumentsError("ttl must be positive and not exceed the store maximum")
        if isinstance(diff, str):
            lines = diff.splitlines()
        else:
            lines = [part for entry in map(str, diff) for part in (entry.splitlines() or [entry])]
        try:
            plain_args = json.loads(canonical_json(dict(args)))
        except (TypeError, ValueError) as exc:
            raise InvalidArgumentsError("plan args must be JSON-serializable") from exc
        now = int(self._clock())
        body: dict[str, Any] = {
            "id": secrets.token_hex(16),
            "tool": tool,
            "args": plain_args,
            "precondition": precondition,
            "diff": lines,
            "created_at": now,
            "expires_at": now + int(lifetime.total_seconds()),
        }
        plan = Plan.from_dict({**body, "digest": sha256_hex(canonical_json(body))})
        self._write(plan)
        return plan

    def get(self, plan_id: str, *, allow_expired: bool = False) -> Plan:
        """Load and verify a plan.

        Raises:
            PlanNotFoundError: Unknown or malformed id.
            PlanTamperedError: Stored content does not match its digest.
            PlanExpiredError: The plan expired (unless ``allow_expired``).
        """
        if not isinstance(plan_id, str) or not PLAN_ID_PATTERN.fullmatch(plan_id):
            raise PlanNotFoundError()
        raw = self._read(plan_id)
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise PlanTamperedError("the stored plan is not valid JSON") from exc
        if not isinstance(data, dict):
            raise PlanTamperedError("the stored plan is malformed")
        plan = Plan.from_dict(data)
        if plan.id != plan_id:
            raise PlanTamperedError("the stored plan id does not match")
        if not allow_expired and plan.is_expired(self._clock()):
            raise PlanExpiredError()
        return plan

    def _write(self, plan: Plan) -> None:
        text = canonical_json(plan.to_dict())
        if self._dir is None:
            with self._lock:
                self._memory[plan.id] = text
            return
        fd = os.open(self._dir / f"{plan.id}.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)

    def _read(self, plan_id: str) -> str:
        if self._dir is None:
            with self._lock:
                text = self._memory.get(plan_id)
            if text is None:
                raise PlanNotFoundError()
            return text
        try:
            fd = os.open(self._dir / f"{plan_id}.json", os.O_RDONLY | _NOFOLLOW)
        except FileNotFoundError as exc:
            raise PlanNotFoundError() from exc
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            return handle.read()
