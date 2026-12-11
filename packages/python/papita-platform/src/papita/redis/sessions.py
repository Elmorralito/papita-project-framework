"""Server-side sessions with sliding idle timeout, absolute cap and revocation.

Layout (all keys TTL-bounded):

* ``<root>:session:s:<digest(session_id)>`` - hash with principal, tenant, created,
  last seen, absolute expiry, idle timeout and metadata. Its TTL *is* the idle timeout,
  refreshed on every :meth:`RedisSessionStore.touch` but never past the absolute cap.
* ``<root>:session:p:<digest(principal_id)>`` - sorted set of the principal's session
  digests ordered by creation, used for the concurrency cap and ``revoke_all``.

Idle and absolute expiry are enforced twice: by the key TTL (Redis clock) and inside the
``touch`` script against the stored last-seen and absolute timestamps (application
clock). Whichever deadline comes first wins, so a lost or extended TTL cannot keep a
session alive. Keep replica clocks NTP-synchronised.

Session ids are 256-bit random tokens. Only their SHA-256 digest is stored, so a Redis
dump or replica does not yield usable bearer tokens, and principal ids are hashed so
personal data stays out of key names. A stateless token (e.g. a JWT ``sid`` claim) is
revoked server-side by validating it with ``touch`` on every request.

Principal ids must be unique across tenants, because ``revoke_all`` and the concurrency
cap are per principal. If ids are only unique within a tenant, pass a composite such as
``f"{tenant_id}/{user_id}"``.

Concurrency cap: when ``max_sessions_per_principal`` is reached, ``create`` atomically
evicts the *oldest* sessions so a new login always succeeds and the cap always holds.
Rejecting the new login instead would let a forgotten or stolen session lock the owner
out until it expires; evicting the oldest favours the person who is authenticating now
(who has just proven the credentials). Pair it with login notifications and
``revoke_all`` on password change.

The store FAILS CLOSED. Any Redis error raises
:class:`~papita.core.errors.ServiceUnavailableError` (HTTP 503) and an unreadable record is
treated as absent; a session is never considered valid without a successful lookup.

Redis Cluster: ``create``, ``touch``, ``revoke`` and ``revoke_all`` touch keys named from
data stored in Redis (the principal index or session hash), so all keys must share a
slot; use ``KeyBuilder(..., cluster_hash_tag=True)`` there. Single-node, replicated and
Sentinel deployments need nothing extra.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from papita.core.errors import ServiceUnavailableError
from papita.redis._client import LuaScript, RedisClient, RedisError, as_text, to_milliseconds
from papita.redis.keys import KeyBuilder, digest_segment, validate_segment

logger = logging.getLogger(__name__)

SESSION_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{22,256}")
MAX_METADATA_BYTES = 4096
_SESSION_ID_BYTES = 32

_CREATE = LuaScript(
    """
local now = tonumber(ARGV[1])
local idle = tonumber(ARGV[2])
local absolute_at = tonumber(ARGV[3])
local member = ARGV[4]
local prefix = ARGV[8]
redis.call('HSET', KEYS[1], 'principal', ARGV[5], 'tenant', ARGV[6], 'created', ARGV[1],
  'seen', ARGV[1], 'absolute', ARGV[3], 'idle', ARGV[2], 'metadata', ARGV[7], 'index', KEYS[2])
redis.call('PEXPIRE', KEYS[1], math.min(idle, absolute_at - now))
for _, m in ipairs(redis.call('ZRANGE', KEYS[2], 0, -1)) do
  if redis.call('EXISTS', prefix .. m) == 0 then redis.call('ZREM', KEYS[2], m) end
end
local score = now
local top = redis.call('ZRANGE', KEYS[2], -1, -1, 'WITHSCORES')
if #top == 2 and tonumber(top[2]) >= score then score = tonumber(top[2]) + 1 end
redis.call('ZADD', KEYS[2], score, member)
local evicted = 0
local cap = tonumber(ARGV[9])
if cap > 0 then
  local overflow = redis.call('ZCARD', KEYS[2]) - cap
  if overflow > 0 then
    for _, m in ipairs(redis.call('ZRANGE', KEYS[2], 0, overflow - 1)) do
      redis.call('DEL', prefix .. m)
      redis.call('ZREM', KEYS[2], m)
      evicted = evicted + 1
    end
  end
end
if redis.call('PTTL', KEYS[2]) < absolute_at - now then
  redis.call('PEXPIRE', KEYS[2], absolute_at - now)
end
return evicted
"""
)

_TOUCH = LuaScript(
    """
local fields = redis.call('HGETALL', KEYS[1])
if #fields == 0 then return false end
local rec = {}
for i = 1, #fields, 2 do rec[fields[i]] = fields[i + 1] end
local now = tonumber(ARGV[1])
local absolute_at = tonumber(rec['absolute'])
local idle = tonumber(rec['idle'])
local seen = tonumber(rec['seen'])
if not absolute_at or not idle or not seen or now >= absolute_at or now - seen >= idle then
  redis.call('DEL', KEYS[1])
  if rec['index'] then redis.call('ZREM', rec['index'], ARGV[2]) end
  return false
end
if now > seen then redis.call('HSET', KEYS[1], 'seen', ARGV[1]) end
local ttl = math.min(idle, absolute_at - now)
redis.call('PEXPIRE', KEYS[1], ttl)
return {rec['principal'] or '', rec['tenant'] or '', rec['created'] or '', rec['absolute'],
  rec['metadata'] or '{}', string.format('%.0f', now + ttl)}
"""
)

_REVOKE = LuaScript(
    """
local index = redis.call('HGET', KEYS[1], 'index')
local removed = redis.call('DEL', KEYS[1])
if index then redis.call('ZREM', index, ARGV[1]) end
return removed
"""
)

_REVOKE_ALL = LuaScript(
    """
local members = redis.call('ZRANGE', KEYS[1], 0, -1)
local removed = 0
for _, m in ipairs(members) do
  removed = removed + redis.call('DEL', ARGV[1] .. m)
end
redis.call('DEL', KEYS[1])
return removed
"""
)


def _from_ms(value: str) -> datetime:
    return datetime.fromtimestamp(int(value) / 1000, tz=UTC)


@dataclass(frozen=True, slots=True)
class SessionRecord:
    """A live session as returned by :meth:`RedisSessionStore.touch`.

    ``expires_at`` is the current idle deadline (already capped by ``absolute_expires_at``).
    The session id is excluded from ``repr`` so records can be logged safely.
    """

    session_id: str = field(repr=False)
    principal_id: str
    tenant_id: str
    created_at: datetime
    expires_at: datetime
    absolute_expires_at: datetime
    metadata: Mapping[str, Any] = field(default_factory=dict)


def _parse_record(session_id: str, raw: Sequence[object]) -> SessionRecord:
    principal, tenant, created, absolute, metadata, expires = (as_text(part) or "" for part in raw)
    decoded = json.loads(metadata)
    if not principal or not isinstance(decoded, dict):
        raise ValueError("malformed session record")
    return SessionRecord(
        session_id=session_id,
        principal_id=principal,
        tenant_id=tenant,
        created_at=_from_ms(created),
        expires_at=_from_ms(expires),
        absolute_expires_at=_from_ms(absolute),
        metadata=decoded,
    )


class RedisSessionStore:
    """Sliding-idle session store with an absolute cap and optional concurrency cap.

    Args:
        client: Redis client (use the security-state database; see :mod:`papita.redis`).
        keys: Key builder for this deployment.
        idle_timeout: Inactivity after which a session expires.
        absolute_timeout: Maximum lifetime regardless of activity (>= ``idle_timeout``).
        max_sessions_per_principal: Concurrent sessions kept per principal (oldest
            evicted first); ``None`` for no cap.
        clock: Seconds since the epoch (injectable for tests).
    """

    def __init__(
        self,
        client: RedisClient,
        keys: KeyBuilder,
        idle_timeout: timedelta | int,
        absolute_timeout: timedelta | int,
        max_sessions_per_principal: int | None = None,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._idle_ms = to_milliseconds(idle_timeout, name="idle_timeout")
        self._absolute_ms = to_milliseconds(absolute_timeout, name="absolute_timeout")
        if self._absolute_ms < self._idle_ms:
            raise ValueError("absolute_timeout must be >= idle_timeout")
        if max_sessions_per_principal is not None and max_sessions_per_principal < 1:
            raise ValueError("max_sessions_per_principal must be >= 1 or None")
        self._client = client
        self._keys = keys
        self._max_sessions = max_sessions_per_principal or 0
        self._clock = clock
        self._session_prefix = keys.build("session", "s") + ":"

    def _session_key(self, session_id: str) -> tuple[str, str]:
        member = digest_segment(session_id)
        return self._session_prefix + member, member

    def _principal_key(self, principal_id: str) -> str:
        if not principal_id or len(principal_id) > 256:
            raise ValueError("principal_id must be 1-256 chars")
        return self._keys.build("session", "p", digest_segment(principal_id))

    def _now_ms(self) -> int:
        return int(self._clock() * 1000)

    def _unavailable(self, operation: str, exc: BaseException) -> ServiceUnavailableError:
        logger.warning(
            "session store %s failed; failing closed",
            operation,
            extra={"error_type": type(exc).__name__},
        )
        return ServiceUnavailableError()

    def create(
        self,
        principal_id: str,
        tenant_id: str,
        metadata: Mapping[str, Any] | None = None,
    ) -> str:
        """Start a session and return its id (a 256-bit URL-safe token).

        ``metadata`` must be JSON-serialisable and at most 4 KiB; keep secrets out of it.
        """
        validate_segment(tenant_id, what="tenant_id")
        principal_key = self._principal_key(principal_id)
        encoded = json.dumps(dict(metadata or {}), separators=(",", ":"), ensure_ascii=False)
        if len(encoded.encode("utf-8")) > MAX_METADATA_BYTES:
            raise ValueError(f"session metadata exceeds {MAX_METADATA_BYTES} bytes")
        session_id = secrets.token_urlsafe(_SESSION_ID_BYTES)
        session_key, member = self._session_key(session_id)
        now = self._now_ms()
        try:
            evicted = _CREATE(
                self._client,
                [session_key, principal_key],
                [
                    now,
                    self._idle_ms,
                    now + self._absolute_ms,
                    member,
                    principal_id,
                    tenant_id,
                    encoded,
                    self._session_prefix,
                    self._max_sessions,
                ],
            )
        except RedisError as exc:
            raise self._unavailable("create", exc) from exc
        if evicted:
            logger.info("session cap reached; evicted oldest sessions", extra={"evicted": int(evicted)})
        return session_id

    def touch(self, session_id: str) -> SessionRecord | None:
        """Validate a session and slide its idle deadline; ``None`` if absent or expired.

        Raises :class:`~papita.core.errors.ServiceUnavailableError` if Redis fails, so the
        caller can never mistake an outage for a valid session.
        """
        if not isinstance(session_id, str) or not SESSION_ID_PATTERN.fullmatch(session_id):
            return None
        session_key, member = self._session_key(session_id)
        try:
            raw = _TOUCH(self._client, [session_key], [self._now_ms(), member])
        except RedisError as exc:
            raise self._unavailable("touch", exc) from exc
        if not raw:
            return None
        try:
            record = _parse_record(session_id, raw)
        except (TypeError, ValueError) as exc:
            logger.warning(
                "session record unreadable; treating as absent", extra={"error_type": type(exc).__name__}
            )
            return None
        return record

    def revoke(self, session_id: str) -> bool:
        """End one session (logout). Returns whether it existed; raises on Redis errors."""
        if not isinstance(session_id, str) or not SESSION_ID_PATTERN.fullmatch(session_id):
            return False
        session_key, member = self._session_key(session_id)
        try:
            return int(_REVOKE(self._client, [session_key], [member])) > 0
        except RedisError as exc:
            raise self._unavailable("revoke", exc) from exc

    def revoke_all(self, principal_id: str) -> int:
        """End every session of a principal (password change, deactivation).

        Returns how many live sessions were removed; raises on Redis errors.
        """
        principal_key = self._principal_key(principal_id)
        try:
            return int(_REVOKE_ALL(self._client, [principal_key], [self._session_prefix]))
        except RedisError as exc:
            raise self._unavailable("revoke_all", exc) from exc
