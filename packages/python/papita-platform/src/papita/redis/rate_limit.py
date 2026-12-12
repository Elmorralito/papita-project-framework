"""Distributed sliding-window rate limiting (sorted-set log, one atomic Lua call).

Each tier keeps a sorted set of request timestamps. A hit prunes expired entries, checks
every tier and records the request in all of them only if *every* tier has room, so
prune/check/add cannot race across replicas and a denied request never consumes quota.

The caller supplies the key (e.g. ``"login:" + client_ip``). Resolve client IPs with
:class:`papita.web.client_ip.TrustedProxies` rather than trusting ``X-Forwarded-For``.
Keys are hashed before use, so identifiers such as e-mail addresses never appear in Redis.

Failure policy on Redis errors:

* ``FailurePolicy.OPEN`` allows the request (availability first) - general API quotas.
* ``FailurePolicy.CLOSED`` denies it - use this for authentication, password reset,
  OTP verification and any other brute-forceable endpoint.

Timestamps come from the application clock; keep replica clocks NTP-synchronised.
"""

from __future__ import annotations

import logging
import math
import secrets
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from papita.core.errors import RateLimitedError
from papita.redis._client import LuaScript, RedisClient, RedisError
from papita.redis.keys import KeyBuilder, digest_segment, validate_segment

logger = logging.getLogger(__name__)

_HIT = LuaScript(
    """
local now = tonumber(ARGV[1])
local member = ARGV[2]
local allowed = 1
local retry = 0
local counts = {}
for i = 1, #KEYS do
  local limit = tonumber(ARGV[1 + 2 * i])
  local window = tonumber(ARGV[2 + 2 * i])
  redis.call('ZREMRANGEBYSCORE', KEYS[i], '-inf', now - window)
  local count = redis.call('ZCARD', KEYS[i])
  counts[i] = count
  if count >= limit then
    allowed = 0
    local oldest = redis.call('ZRANGE', KEYS[i], 0, count - limit, 'WITHSCORES')
    local wait = tonumber(oldest[#oldest]) + window - now
    if wait > retry then retry = wait end
  end
end
local remaining = 0
if allowed == 1 then
  remaining = -1
  for i = 1, #KEYS do
    local limit = tonumber(ARGV[1 + 2 * i])
    local window = tonumber(ARGV[2 + 2 * i])
    redis.call('ZADD', KEYS[i], now, member)
    redis.call('PEXPIRE', KEYS[i], window)
    local left = limit - counts[i] - 1
    if remaining < 0 or left < remaining then remaining = left end
  end
end
return {allowed, remaining, retry}
"""
)

_RESET = LuaScript(
    """
local removed = 0
for _, key in ipairs(KEYS) do removed = removed + redis.call('DEL', key) end
return removed
"""
)


class FailurePolicy(StrEnum):
    """What a limiter decides when Redis cannot be reached."""

    OPEN = "open"
    CLOSED = "closed"


@dataclass(frozen=True, slots=True)
class RateLimitTier:
    """At most ``limit`` requests per sliding ``window_seconds``."""

    limit: int
    window_seconds: int

    def __post_init__(self) -> None:
        if self.limit < 1 or self.window_seconds < 1:
            raise ValueError("limit and window_seconds must be >= 1")


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    """Outcome of one hit.

    ``remaining`` is the smallest remaining quota across tiers. ``degraded`` is true when
    the decision came from the failure policy because Redis was unavailable.
    """

    allowed: bool
    remaining: int
    retry_after_seconds: int
    degraded: bool = False


def raise_if_limited(decision: RateLimitDecision) -> None:
    """Raise :class:`~papita.core.errors.RateLimitedError` (HTTP 429) when denied."""
    if not decision.allowed:
        raise RateLimitedError(decision.retry_after_seconds)


class SlidingWindowRateLimiter:
    """Sliding-window limiter with one or more tiers (e.g. 5/minute and 20/hour).

    Args:
        client: Redis client.
        keys: Key builder for this deployment.
        limit: Requests allowed per ``window_seconds`` (the primary tier).
        window_seconds: Primary window length.
        failure_policy: Decision on Redis errors; use ``CLOSED`` for auth endpoints.
        name: Limiter name, part of the key so independent limiters never share buckets.
        extra_tiers: Additional tiers that must all have room for a hit to be allowed.
        clock: Seconds since the epoch (injectable for tests).
    """

    def __init__(
        self,
        client: RedisClient,
        keys: KeyBuilder,
        limit: int,
        window_seconds: int,
        *,
        failure_policy: FailurePolicy = FailurePolicy.OPEN,
        name: str = "default",
        extra_tiers: Sequence[RateLimitTier] = (),
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._client = client
        self._keys = keys
        self._name = validate_segment(name, what="limiter name")
        self.tiers: tuple[RateLimitTier, ...] = (RateLimitTier(limit, window_seconds), *extra_tiers)
        windows = [tier.window_seconds for tier in self.tiers]
        if len(set(windows)) != len(windows):
            raise ValueError("each tier needs a distinct window_seconds")
        self.failure_policy = FailurePolicy(failure_policy)
        self._clock = clock

    def _tier_keys(self, key: str) -> list[str]:
        if not key:
            raise ValueError("rate limit key must be non-empty")
        hashed = digest_segment(key)
        return [
            self._keys.build("ratelimit", self._name, f"{tier.window_seconds}s", hashed)
            for tier in self.tiers
        ]

    def hit(self, key: str) -> RateLimitDecision:
        """Record one request for ``key`` if every tier allows it."""
        tier_keys = self._tier_keys(key)
        now_ms = int(self._clock() * 1000)
        args: list[str | int] = [now_ms, f"{now_ms}-{secrets.token_hex(8)}"]
        for tier in self.tiers:
            args.extend((tier.limit, tier.window_seconds * 1000))
        try:
            raw = _HIT(self._client, tier_keys, args)
            allowed, remaining, retry_ms = (int(part) for part in raw)
        except (RedisError, TypeError, ValueError) as exc:
            return self._degraded(exc)
        return RateLimitDecision(
            allowed=allowed == 1,
            remaining=max(0, remaining),
            retry_after_seconds=0 if allowed == 1 else max(1, math.ceil(retry_ms / 1000)),
        )

    def reset(self, key: str) -> bool:
        """Clear ``key``'s buckets (e.g. after a successful login); ``False`` on Redis errors."""
        try:
            _RESET(self._client, self._tier_keys(key))
        except RedisError as exc:
            logger.warning(
                "rate limiter reset failed",
                extra={"limiter": self._name, "error_type": type(exc).__name__},
            )
            return False
        return True

    def _degraded(self, exc: BaseException) -> RateLimitDecision:
        logger.warning(
            "rate limiter unavailable; failing %s",
            self.failure_policy.value,
            extra={"limiter": self._name, "error_type": type(exc).__name__},
        )
        if self.failure_policy is FailurePolicy.OPEN:
            return RateLimitDecision(
                allowed=True,
                remaining=min(tier.limit for tier in self.tiers),
                retry_after_seconds=0,
                degraded=True,
            )
        return RateLimitDecision(
            allowed=False,
            remaining=0,
            retry_after_seconds=min(tier.window_seconds for tier in self.tiers),
            degraded=True,
        )
