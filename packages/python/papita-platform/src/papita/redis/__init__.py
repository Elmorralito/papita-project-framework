"""Redis building blocks: key naming, versioned cache, rate limiting, idempotency, sessions.

Requires the ``redis`` extra (``papita-platform[redis]``). All components take a
synchronous client satisfying :class:`RedisClient` (``redis.Redis`` does) and a
:class:`KeyBuilder` that namespaces keys as ``papita:<app>:<env>:...``.

Deployment requirements
-----------------------

**Separate cache from security state.** Sessions, the per-principal session index,
idempotency records and rate-limit buckets are security state: evicting them silently
resurrects revoked sessions, lifts concurrency caps, re-runs side effects or resets
brute-force counters. Never let memory pressure evict them:

* Required: a dedicated Redis instance for security state with
  ``maxmemory-policy noeviction``. Writes then fail loudly when memory is full: the
  session and idempotency stores fail closed, and rate limiters follow their
  ``FailurePolicy`` (use ``CLOSED`` for auth). ``maxmemory-policy`` is per instance, not
  per logical database, so a separate database on a shared instance only helps if that
  whole instance runs ``noeviction``.
* Never use ``volatile-*`` or ``allkeys-*`` policies where security state lives. Every key
  written here carries a TTL, so ``volatile-*`` policies evict exactly these keys.
* Eviction policies (``allkeys-lru``, ``volatile-*``, ...) belong only on cache-only
  instances used by :class:`VersionedCache`. Give cache and security state distinct
  clients and ``KeyBuilder`` apps or prefixes so they can be monitored and flushed
  independently.

**Authenticate and encrypt.** Require ACL users or ``requirepass`` and TLS
(``rediss://``) for anything beyond a loopback development instance. Load the URL and
credentials from a secret store or environment; never ship defaults containing a
password. Restrict network access to the application, and disable or rename dangerous
commands (``FLUSHALL``, ``CONFIG``, ``KEYS``) for the application's ACL user.

**Failure behaviour.** :class:`VersionedCache` degrades to the loader;
:class:`SlidingWindowRateLimiter` follows its :class:`FailurePolicy` (use ``CLOSED`` for
authentication endpoints); :class:`RedisIdempotencyStore` and :class:`RedisSessionStore`
fail closed with :class:`~papita.core.errors.ServiceUnavailableError`.

**Redis Cluster.** Multi-key scripts need their keys in one slot; build keys with
``KeyBuilder(..., cluster_hash_tag=True)`` when running against a cluster.
"""

from papita.core._optional import require

require("redis", extra="redis")

from papita.redis._client import LuaScript, RedisClient  # noqa: E402
from papita.redis.cache import Serializer, VersionedCache  # noqa: E402
from papita.redis.idempotency import RedisIdempotencyStore, run_idempotent_releasing  # noqa: E402
from papita.redis.keys import SEGMENT_PATTERN, KeyBuilder, digest_segment, validate_segment  # noqa: E402
from papita.redis.rate_limit import (  # noqa: E402
    FailurePolicy,
    RateLimitDecision,
    RateLimitTier,
    SlidingWindowRateLimiter,
    raise_if_limited,
)
from papita.redis.sessions import RedisSessionStore, SessionRecord  # noqa: E402

__all__ = [
    "SEGMENT_PATTERN",
    "FailurePolicy",
    "KeyBuilder",
    "LuaScript",
    "RateLimitDecision",
    "RateLimitTier",
    "RedisClient",
    "RedisIdempotencyStore",
    "RedisSessionStore",
    "Serializer",
    "SessionRecord",
    "SlidingWindowRateLimiter",
    "VersionedCache",
    "digest_segment",
    "raise_if_limited",
    "run_idempotent_releasing",
    "validate_segment",
]
