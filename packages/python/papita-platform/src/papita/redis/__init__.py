"""Redis building blocks: key naming, versioned cache, rate limiting, idempotency, sessions.

Requires the ``redis`` extra (``papita-platform[redis]``). All components take a
synchronous client satisfying :class:`RedisClient` (``redis.Redis`` does) and a
:class:`KeyBuilder` that namespaces keys as ``papita:<app>:<env>:...``.

Deployment requirements
-----------------------

**Separate cache from security state.** Sessions, idempotency records and rate-limit
buckets are security state: evicting them silently resurrects revoked sessions, re-runs
side effects or resets brute-force counters. Never let cache pressure evict them:

* Preferred: a dedicated Redis instance (or at least a separate logical database and
  client) for security state with ``maxmemory-policy noeviction`` (writes fail loudly
  when full, and the session store then fails closed) or ``volatile-lru``/``volatile-ttl``.
  Every key written here carries a TTL, so ``volatile-*`` policies keep working.
* Avoid ``allkeys-*`` policies on any instance that holds security state. If cache and
  security state must share one instance, use ``volatile-*`` and give them distinct
  ``KeyBuilder`` apps or prefixes so they can be monitored and flushed independently.
  Note that ``maxmemory-policy`` is per instance, not per logical database.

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
