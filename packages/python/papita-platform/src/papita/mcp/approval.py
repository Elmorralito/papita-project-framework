"""Human approval of plans: an interactive CLI issues one-time HMAC grants; apply verifies them.

The grant MAC covers every plan field (including its digest) plus the approver, a 128-bit
nonce and the grant expiry, under a domain-separation prefix. Verification is constant time,
checks expiry, optionally re-checks the precondition, and burns the nonce last so a grant
works exactly once.

HMAC is symmetric: whoever can verify can also mint grants. Keep the approval secret out of
any process an agent can script, or verify in a separate trusted process.
"""

from __future__ import annotations

import builtins
import datetime as dt
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Protocol, TextIO

from papita.core.settings import require_secret
from papita.mcp._canonical import canonical_json
from papita.mcp._fs import ensure_private_dir, fsync_dir
from papita.mcp.errors import (
    ApprovalRefusedError,
    ApprovalSecretError,
    GrantExpiredError,
    GrantInvalidError,
    GrantReplayedError,
    PlanExpiredError,
    PreconditionFailedError,
)
from papita.mcp.plans import Plan
from papita.mcp.redaction import redact

GRANT_VERSION = 1
MIN_SECRET_LENGTH = 32
MAX_GRANT_TTL = timedelta(hours=1)
CLOCK_SKEW_SECONDS = 60
_DOMAIN = b"papita.mcp.approval.v1\n"
_NONCE = re.compile(r"^[0-9a-f]{32}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_APPROVER = re.compile(r"^[A-Za-z0-9._@+-]{1,128}$")
_UNSAFE_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})
_TAG_CHARS = range(0xE0000, 0xE0080)
# Reserved slot inside the invisible-operator block, and Hangul fillers that render blank
_EXTRA_UNSAFE = frozenset({"\u2065", "\u3164", "\uffa0"})
_GRANT_FIELDS = frozenset({"plan_id", "plan_digest", "approver", "nonce", "issued_at", "expires_at", "mac"})


class SecretLike(Protocol):
    """Anything exposing ``get_secret_value()``, e.g. ``pydantic.SecretStr``."""

    def get_secret_value(self) -> str:
        """Return the raw secret."""
        ...


SecretInput = str | bytes | SecretLike
"""Accepted forms of the approval secret."""


def _secret_bytes(secret: SecretInput) -> bytes:
    """Validate the approval secret and return its bytes; fail closed on anything weak."""
    getter = getattr(secret, "get_secret_value", None)
    raw = getter() if callable(getter) else secret
    if isinstance(raw, bytes):
        if len(raw) < MIN_SECRET_LENGTH or len(set(raw)) < 8:
            raise ApprovalSecretError()
        return raw
    if not isinstance(raw, str):
        raise ApprovalSecretError()
    try:
        require_secret(raw, name="approval secret", min_length=MIN_SECRET_LENGTH)
    except ValueError as exc:
        raise ApprovalSecretError() from exc
    return raw.encode("utf-8")


@dataclass(frozen=True, slots=True)
class ApprovalGrant:
    """A one-time, expiring approval of one exact plan."""

    plan_id: str
    plan_digest: str
    approver: str
    nonce: str
    issued_at: int
    expires_at: int
    mac: str

    def to_dict(self) -> dict[str, Any]:
        """Plain JSON form (safe to store; it contains no secret)."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ApprovalGrant:
        """Parse a stored grant; shape errors raise :class:`GrantInvalidError`."""
        if set(data) != _GRANT_FIELDS:
            raise GrantInvalidError()
        try:
            grant = cls(
                plan_id=str(data["plan_id"]),
                plan_digest=str(data["plan_digest"]),
                approver=str(data["approver"]),
                nonce=str(data["nonce"]),
                issued_at=int(data["issued_at"]),
                expires_at=int(data["expires_at"]),
                mac=str(data["mac"]),
            )
        except (TypeError, ValueError) as exc:
            raise GrantInvalidError() from exc
        if not _NONCE.fullmatch(grant.nonce) or not _HEX64.fullmatch(grant.mac):
            raise GrantInvalidError()
        return grant


def _mac(key: bytes, plan: Plan, *, approver: str, nonce: str, issued_at: int, expires_at: int) -> str:
    message = canonical_json(
        {
            "v": GRANT_VERSION,
            "plan": plan.to_dict(),
            "approver": approver,
            "nonce": nonce,
            "issued_at": issued_at,
            "expires_at": expires_at,
        }
    )
    return hmac.new(key, _DOMAIN + message.encode("utf-8"), hashlib.sha256).hexdigest()


class NonceStore(Protocol):
    """Records used grant nonces."""

    def burn(self, nonce: str, *, expires_at: int) -> bool:
        """Mark ``nonce`` used; ``True`` on first use, ``False`` if it was already used."""
        ...


class InMemoryNonceStore:
    """Process-local nonce store (single replica / tests). Expired nonces are pruned."""

    def __init__(self, *, clock: Callable[[], float] = time.time) -> None:
        self._used: dict[str, int] = {}
        self._lock = threading.Lock()
        self._clock = clock

    def burn(self, nonce: str, *, expires_at: int) -> bool:
        """Mark ``nonce`` used; ``True`` on first use."""
        now = self._clock()
        with self._lock:
            for key in [k for k, exp in self._used.items() if exp < now]:
                del self._used[key]
            if nonce in self._used:
                return False
            self._used[nonce] = expires_at
            return True


class FileNonceStore:
    """Cross-process nonce store: one ``O_EXCL`` file per nonce in a private ``0o700`` directory.

    A pre-existing directory must be owned by the current user and grant no group/other
    access (POSIX), otherwise construction raises :class:`PermissionError`. Burns are
    fsynced (file and directory) so a used nonce survives a crash.
    """

    def __init__(self, directory: str | Path) -> None:
        self._dir = Path(directory)
        ensure_private_dir(self._dir)

    def burn(self, nonce: str, *, expires_at: int) -> bool:
        """Mark ``nonce`` used; ``True`` on first use."""
        if not _NONCE.fullmatch(nonce):
            raise GrantInvalidError()
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(self._dir / nonce, flags, 0o600)
        except FileExistsError:
            return False
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(str(int(expires_at)))
            handle.flush()
            os.fsync(handle.fileno())
        fsync_dir(self._dir)
        return True

    def prune(self, *, now: float | None = None) -> int:
        """Delete nonce files whose grants expired; returns how many were removed.

        A file is kept until both its recorded expiry and ``mtime + MAX_GRANT_TTL`` (plus
        clock skew) have passed, so an empty or partially written file (crash during
        :meth:`burn`) cannot be pruned while its grant may still be valid.
        """
        cutoff = time.time() if now is None else now
        bound = MAX_GRANT_TTL.total_seconds() + CLOCK_SKEW_SECONDS
        removed = 0
        for path in self._dir.iterdir():
            if not _NONCE.fullmatch(path.name):
                continue
            try:
                keep_until = path.stat().st_mtime + bound
            except OSError:
                continue
            try:
                text = path.read_text(encoding="ascii").strip()
            except (OSError, ValueError):
                text = ""
            if text.isdigit():
                keep_until = max(keep_until, int(text))
            if keep_until < cutoff:
                path.unlink(missing_ok=True)
                removed += 1
        return removed


def _is_unsafe(char: str) -> bool:
    return (
        unicodedata.category(char) in _UNSAFE_CATEGORIES or ord(char) in _TAG_CHARS or char in _EXTRA_UNSAFE
    )


def _escape_char(char: str) -> str:
    code = ord(char)
    if code <= 0xFF:
        return f"\\x{code:02x}"
    return f"\\u{code:04x}" if code <= 0xFFFF else f"\\U{code:08x}"


def _printable(text: str) -> str:
    """Escape every control, format (bidi, zero-width, tag), line/paragraph separator and filler character.

    Applied per field before lines are composed, so a plan cannot add fake lines,
    reorder text visually, hide text or rewrite the operator's terminal.
    """
    return "".join(_escape_char(char) if _is_unsafe(char) else char for char in text)


def _fmt_ts(epoch: int) -> str:
    return dt.datetime.fromtimestamp(epoch, dt.UTC).isoformat()


def _default_isatty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _default_approver() -> str:
    try:
        return getpass.getuser()
    except (OSError, KeyError):
        return "operator"


def render_plan(plan: Plan) -> str:
    """Human-readable plan summary.

    Arguments are redacted and dumped as ASCII-only JSON; every other field and each diff
    entry is escaped individually (controls including newlines and tabs, bidi overrides,
    zero-width characters), so one plan line always renders as one terminal line.

    Args:
        plan: The plan to show.

    Returns:
        The rendered text.
    """
    args = json.dumps(redact(plan.body()["args"]), indent=2, sort_keys=True, ensure_ascii=True)
    precondition = _printable(plan.precondition) if plan.precondition is not None else "(none)"
    lines = [
        f"plan id:      {_printable(plan.id)}",
        f"tool:         {_printable(plan.tool)}",
        f"created at:   {_fmt_ts(plan.created_at)}",
        f"expires at:   {_fmt_ts(plan.expires_at)}",
        f"precondition: {precondition}",
        f"digest:       {_printable(plan.digest)}",
        "arguments:",
        *(f"  {_printable(line)}" for line in args.splitlines()),
        "diff:",
        *(f"  {_printable(line)}" for line in plan.diff),
    ]
    return "\n".join(lines)


def approve_cli(
    plan: Plan,
    *,
    secret: SecretInput,
    approver: str | None = None,
    input: Callable[[str], str] = builtins.input,
    output: TextIO | None = None,
    isatty: Callable[[], bool] = _default_isatty,
    ttl: timedelta = timedelta(minutes=5),
    prefix_length: int = 8,
    clock: Callable[[], float] = time.time,
) -> ApprovalGrant:
    """Show ``plan`` to a human on a real terminal and, if they retype the digest prefix, grant it.

    Raises:
        ApprovalSecretError: The secret is missing or weak (checked first).
        ApprovalRefusedError: No TTY, input aborted, or the typed prefix does not match.
        PlanTamperedError / PlanExpiredError: The plan cannot be approved.
    """
    key = _secret_bytes(secret)
    if not 6 <= prefix_length <= 64:
        raise ValueError("prefix_length must be between 6 and 64")
    if not timedelta(0) < ttl <= MAX_GRANT_TTL:
        raise ValueError("ttl must be positive and at most one hour")
    if not isatty():
        raise ApprovalRefusedError("Approval requires an interactive terminal.")
    plan.verify()
    now = int(clock())
    if plan.is_expired(now):
        raise PlanExpiredError()
    who = approver if approver is not None else _default_approver()
    if not _APPROVER.fullmatch(who):
        raise ApprovalRefusedError("The approver name is invalid.")

    out = output if output is not None else sys.stdout
    print(render_plan(plan), file=out)
    try:
        typed = input(f"\nType the first {prefix_length} characters of the digest to approve: ")
    except (EOFError, KeyboardInterrupt) as exc:
        raise ApprovalRefusedError("Approval aborted.") from exc
    if not hmac.compare_digest(typed.strip().lower().encode(), plan.digest[:prefix_length].encode()):
        raise ApprovalRefusedError("The digest prefix does not match; not approved.")

    nonce = secrets.token_hex(16)
    expires_at = min(plan.expires_at, now + int(ttl.total_seconds()))
    grant = ApprovalGrant(
        plan_id=plan.id,
        plan_digest=plan.digest,
        approver=who,
        nonce=nonce,
        issued_at=now,
        expires_at=expires_at,
        mac=_mac(key, plan, approver=who, nonce=nonce, issued_at=now, expires_at=expires_at),
    )
    print(f"Approved: one-time grant valid until {_fmt_ts(expires_at)}.", file=out)
    return grant


def _precondition_holds(expected: str | None, observed: str | None) -> bool:
    """Whether the live state matches the plan; a recorded precondition is never skipped."""
    if expected is None and observed is None:
        return True
    if expected is None or observed is None:
        return False
    return hmac.compare_digest(observed.encode(), expected.encode())


def verify_grant(
    plan: Plan,
    grant: ApprovalGrant,
    *,
    secret: SecretInput,
    nonce_store: NonceStore,
    precondition: str | None = None,
    clock: Callable[[], float] = time.time,
) -> ApprovalGrant:
    """Authorize applying ``plan``; burns the grant nonce on success.

    Args:
        precondition: The live state fingerprint. It must equal ``plan.precondition``
            or :class:`PreconditionFailedError` is raised (the nonce is not burned in
            that case). Omitting it fails closed when the plan recorded a precondition.

    Raises:
        ApprovalSecretError, PlanTamperedError, GrantInvalidError, GrantExpiredError,
        PlanExpiredError, PreconditionFailedError, GrantReplayedError.
    """
    key = _secret_bytes(secret)
    plan.verify()
    if grant.plan_id != plan.id or not hmac.compare_digest(grant.plan_digest, plan.digest):
        raise GrantInvalidError()
    expected = _mac(
        key,
        plan,
        approver=grant.approver,
        nonce=grant.nonce,
        issued_at=grant.issued_at,
        expires_at=grant.expires_at,
    )
    if not hmac.compare_digest(expected, grant.mac):
        raise GrantInvalidError()
    now = clock()
    if grant.issued_at > now + CLOCK_SKEW_SECONDS:
        raise GrantInvalidError()
    if now >= grant.expires_at:
        raise GrantExpiredError()
    if plan.is_expired(now):
        raise PlanExpiredError()
    if not _precondition_holds(plan.precondition, precondition):
        raise PreconditionFailedError()
    if not nonce_store.burn(grant.nonce, expires_at=grant.expires_at):
        raise GrantReplayedError()
    return grant
