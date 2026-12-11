"""Tenant-scoped cache-aside with O(1) namespace invalidation.

Entries live at ``<root>:tenant:<id>:cache:<namespace>:v<version>:<digest>``. Invalidating a
namespace increments its version counter, so every older entry becomes unreachable at
once and simply expires by TTL; there is no ``SCAN``/``DEL`` over hashed keys.

A missing version counter starts at a random 48-bit base rather than 0. If the counter
is ever lost (eviction, flush, failover without persistence) the new base cannot land on
a version whose stale entries are still alive.

The cache is never a source of truth: any Redis or decoding error degrades to calling
the loader, and failures are logged with the namespace and error type only (no keys,
values or tenant ids). Use a data-only serializer such as :mod:`json`; never ``pickle``,
because anyone able to write to Redis could then execute code in the application.
"""

from __future__ import annotations

import json
import logging
import secrets
from collections.abc import Callable, Mapping
from datetime import timedelta
from typing import Any, Protocol, TypeVar, cast

from papita.redis._client import LuaScript, RedisClient, RedisError, as_text, to_milliseconds
from papita.redis.keys import KeyBuilder, digest_segment, validate_segment

logger = logging.getLogger(__name__)

T = TypeVar("T")

_READ_VERSION = LuaScript(
    """
local v = redis.call('GET', KEYS[1])
if not v then
  v = ARGV[1]
  redis.call('SET', KEYS[1], v, 'PX', ARGV[2])
end
return v
"""
)

_BUMP_VERSIONS = LuaScript(
    """
for i, key in ipairs(KEYS) do
  if redis.call('EXISTS', key) == 0 then
    redis.call('SET', key, ARGV[i + 1])
  end
  redis.call('INCR', key)
  redis.call('PEXPIRE', key, ARGV[1])
end
return #KEYS
"""
)


class Serializer(Protocol):
    """Value codec; the :mod:`json` module satisfies it."""

    def dumps(self, obj: Any, /) -> str | bytes:
        """Encode ``obj``."""
        ...

    def loads(self, s: str | bytes, /) -> Any:
        """Decode a value produced by :meth:`dumps`."""
        ...


def _canonical(key: str | Mapping[str, Any]) -> str:
    if isinstance(key, str):
        return f"s:{key}"
    return "m:" + json.dumps(dict(key), sort_keys=True, separators=(",", ":"), default=str)


class VersionedCache:
    """Cache-aside helper with per-tenant, per-namespace version counters.

    Args:
        client: Redis client (see :class:`~papita.redis.RedisClient`).
        keys: Key builder for this deployment.
        ttl: Default entry TTL (``timedelta`` or seconds).
        serializer: Codec for values; defaults to :mod:`json`.
        version_ttl: Lifetime of a version counter, set when the counter is created and
            reset by each :meth:`invalidate`; reads do not extend it. Losing a counter only
            causes a round of cache misses, so it can be bounded to avoid unbounded key
            growth.
    """

    def __init__(
        self,
        client: RedisClient,
        keys: KeyBuilder,
        ttl: timedelta | int,
        *,
        serializer: Serializer = json,
        version_ttl: timedelta | int = timedelta(days=7),
    ) -> None:
        self._client = client
        self._keys = keys
        self._ttl_ms = to_milliseconds(ttl, name="ttl")
        self._version_ttl_ms = to_milliseconds(version_ttl, name="version_ttl")
        if self._version_ttl_ms < self._ttl_ms:
            raise ValueError("version_ttl must be at least ttl")
        self._serializer = serializer

    def _version_key(self, tenant_id: str, namespace: str) -> str:
        validate_segment(namespace, what="namespace")
        return self._keys.tenant(tenant_id, "cache", namespace, "version")

    def _entry_key(self, tenant_id: str, namespace: str, version: int, key_digest: str) -> str:
        return self._keys.tenant(tenant_id, "cache", namespace, f"v{version}", key_digest)

    @staticmethod
    def _new_base() -> str:
        return str(secrets.randbits(48))

    def get_or_set(
        self,
        tenant_id: str,
        namespace: str,
        key: str | Mapping[str, Any],
        loader: Callable[[], T],
        *,
        ttl: timedelta | int | None = None,
    ) -> T:
        """Return the cached value for ``key`` or call ``loader`` and cache its result.

        ``key`` may be a string or a mapping of parameters (canonicalised, then hashed).
        Strings and mappings are tagged before hashing, so they never share an entry.
        Loader exceptions propagate and nothing is cached. A cached ``None`` is a hit.
        """
        version_key = self._version_key(tenant_id, namespace)
        key_digest = digest_segment(_canonical(key))
        ttl_ms = self._ttl_ms if ttl is None else to_milliseconds(ttl, name="ttl")
        try:
            version = int(
                _READ_VERSION(self._client, [version_key], [self._new_base(), self._version_ttl_ms])
            )
            entry_key = self._entry_key(tenant_id, namespace, version, key_digest)
            raw = self._client.get(entry_key)
        except (RedisError, TypeError, ValueError) as exc:
            self._log_failure("read", namespace, exc)
            return loader()
        if raw is not None:
            try:
                return cast(T, self._serializer.loads(raw))
            except (TypeError, ValueError) as exc:
                self._log_failure("decode", namespace, exc)
        value = loader()
        self._store(entry_key, namespace, value, ttl_ms)
        return value

    def _store(self, entry_key: str, namespace: str, value: object, ttl_ms: int) -> None:
        try:
            payload = self._serializer.dumps(value)
            self._client.set(entry_key, payload, ex=max(1, ttl_ms // 1000))
        except (RedisError, TypeError, ValueError) as exc:
            self._log_failure("write", namespace, exc)

    def current_version(self, tenant_id: str, namespace: str) -> int | None:
        """Current version of a namespace, or ``None`` when Redis is unavailable."""
        version_key = self._version_key(tenant_id, namespace)
        try:
            raw = as_text(
                _READ_VERSION(self._client, [version_key], [self._new_base(), self._version_ttl_ms])
            )
            return int(raw) if raw is not None else None
        except (RedisError, ValueError) as exc:
            self._log_failure("read", namespace, exc)
            return None

    def invalidate(self, tenant_id: str, namespace: str, *namespaces: str) -> bool:
        """Make every cached entry of the given namespaces unreachable.

        Returns ``False`` when Redis is unavailable; entries then age out by TTL, so keep
        TTLs short for data whose staleness matters.
        """
        names = (namespace, *namespaces)
        version_keys = [self._version_key(tenant_id, name) for name in names]
        try:
            _BUMP_VERSIONS(
                self._client,
                version_keys,
                [self._version_ttl_ms, *(self._new_base() for _ in names)],
            )
        except RedisError as exc:
            self._log_failure("invalidate", ",".join(names), exc)
            return False
        return True

    @staticmethod
    def _log_failure(operation: str, namespace: str, exc: BaseException) -> None:
        logger.warning(
            "redis cache %s failed; continuing without cache",
            operation,
            extra={"cache_namespace": namespace, "error_type": type(exc).__name__},
        )
