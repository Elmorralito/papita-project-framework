from __future__ import annotations

import logging
import threading
from typing import Any

import fakeredis
import pytest

from papita.core.errors import RateLimitedError
from papita.redis import (
    FailurePolicy,
    KeyBuilder,
    RateLimitDecision,
    RateLimitTier,
    SlidingWindowRateLimiter,
    raise_if_limited,
)


def make(client: Any, keys: KeyBuilder, clock: Any, **kwargs: Any) -> SlidingWindowRateLimiter:
    kwargs.setdefault("limit", 3)
    kwargs.setdefault("window_seconds", 60)
    return SlidingWindowRateLimiter(client, keys, clock=clock, **kwargs)


class TestSlidingWindow:
    def test_allows_up_to_limit_then_denies(
        self, client: fakeredis.FakeRedis, keys: KeyBuilder, clock: Any
    ) -> None:
        limiter = make(client, keys, clock)
        decisions = [limiter.hit("login:192.0.2.10") for _ in range(4)]
        assert [d.allowed for d in decisions] == [True, True, True, False]
        assert [d.remaining for d in decisions] == [2, 1, 0, 0]
        assert decisions[-1].retry_after_seconds == 60
        assert not any(d.degraded for d in decisions)

    def test_window_slides(self, client: fakeredis.FakeRedis, keys: KeyBuilder, clock: Any) -> None:
        limiter = make(client, keys, clock)
        limiter.hit("k")
        clock.advance(20)
        limiter.hit("k")
        limiter.hit("k")
        denied = limiter.hit("k")
        assert denied.allowed is False
        assert denied.retry_after_seconds == 40
        clock.advance(40)
        assert limiter.hit("k").allowed is True
        assert limiter.hit("k").allowed is False

    def test_denied_hits_do_not_consume_quota(
        self, client: fakeredis.FakeRedis, keys: KeyBuilder, clock: Any
    ) -> None:
        limiter = make(client, keys, clock, limit=1, window_seconds=10)
        assert limiter.hit("k").allowed
        for _ in range(5):
            clock.advance(1)
            assert not limiter.hit("k").allowed
        clock.advance(5)
        assert limiter.hit("k").allowed

    def test_tiers_must_all_have_room(
        self, client: fakeredis.FakeRedis, keys: KeyBuilder, clock: Any
    ) -> None:
        limiter = make(client, keys, clock, limit=2, window_seconds=1, extra_tiers=[RateLimitTier(3, 60)])
        assert limiter.hit("k").remaining == 1
        assert limiter.hit("k").remaining == 0
        assert not limiter.hit("k").allowed
        clock.advance(1.5)
        third = limiter.hit("k")
        assert third.allowed and third.remaining == 0
        clock.advance(1.5)
        blocked = limiter.hit("k")
        assert not blocked.allowed
        assert 55 <= blocked.retry_after_seconds <= 60
        assert len(limiter.tiers) == 2

    def test_keys_and_names_are_independent_and_hashed(
        self, client: fakeredis.FakeRedis, keys: KeyBuilder, clock: Any
    ) -> None:
        login = make(client, keys, clock, limit=1, name="login")
        api = make(client, keys, clock, limit=1, name="api")
        assert login.hit("user@example.com").allowed
        assert not login.hit("user@example.com").allowed
        assert login.hit("other@example.com").allowed
        assert api.hit("user@example.com").allowed
        names: list[bytes] = client.keys("*")  # type: ignore[assignment]
        stored = b" ".join(names)
        assert b"example.com" not in stored
        assert b":ratelimit:login:60s:" in stored

    def test_reset(self, client: fakeredis.FakeRedis, keys: KeyBuilder, clock: Any) -> None:
        limiter = make(client, keys, clock, limit=1)
        limiter.hit("k")
        assert limiter.reset("k") is True
        assert limiter.hit("k").allowed

    def test_atomic_under_concurrency(self, client: fakeredis.FakeRedis, keys: KeyBuilder) -> None:
        limiter = SlidingWindowRateLimiter(client, keys, 10, 60)
        results: list[bool] = []
        lock = threading.Lock()

        def worker() -> None:
            for _ in range(10):
                allowed = limiter.hit("shared").allowed
                with lock:
                    results.append(allowed)

        threads = [threading.Thread(target=worker) for _ in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert results.count(True) == 10
        assert len(results) == 50


class TestFailurePolicy:
    def test_fail_open(self, failing: Any, keys: KeyBuilder, caplog: pytest.LogCaptureFixture) -> None:
        limiter = SlidingWindowRateLimiter(failing, keys, 5, 60, name="api")
        with caplog.at_level(logging.WARNING, logger="papita.redis.rate_limit"):
            decision = limiter.hit("user@example.com")
        assert decision == RateLimitDecision(allowed=True, remaining=5, retry_after_seconds=0, degraded=True)
        assert "failing open" in caplog.text
        assert "example.com" not in caplog.text

    def test_fail_closed(self, failing: Any, keys: KeyBuilder) -> None:
        limiter = SlidingWindowRateLimiter(
            failing,
            keys,
            5,
            60,
            failure_policy=FailurePolicy.CLOSED,
            extra_tiers=[RateLimitTier(50, 3600)],
        )
        decision = limiter.hit("login:192.0.2.10")
        assert decision == RateLimitDecision(
            allowed=False, remaining=0, retry_after_seconds=60, degraded=True
        )
        with pytest.raises(RateLimitedError):
            raise_if_limited(decision)

    def test_policy_accepts_string_value(self, failing: Any, keys: KeyBuilder) -> None:
        limiter = SlidingWindowRateLimiter(failing, keys, 5, 60, failure_policy="closed")  # type: ignore[arg-type]
        assert limiter.failure_policy is FailurePolicy.CLOSED

    def test_malformed_reply_uses_policy(self, keys: KeyBuilder) -> None:
        class Garbage:
            def evalsha(self, *args: Any, **kwargs: Any) -> Any:
                return [1]

            eval = get = set = evalsha

        limiter = SlidingWindowRateLimiter(Garbage(), keys, 5, 60, failure_policy=FailurePolicy.CLOSED)
        assert limiter.hit("k").degraded

    def test_reset_failure_returns_false(self, failing: Any, keys: KeyBuilder) -> None:
        assert SlidingWindowRateLimiter(failing, keys, 5, 60).reset("k") is False


class TestRaiseIfLimited:
    def test_raises_with_retry_after(self) -> None:
        with pytest.raises(RateLimitedError) as info:
            raise_if_limited(RateLimitDecision(allowed=False, remaining=0, retry_after_seconds=17))
        assert info.value.http_status == 429
        assert info.value.headers["Retry-After"] == "17"

    def test_allowed_is_noop(self) -> None:
        raise_if_limited(RateLimitDecision(allowed=True, remaining=1, retry_after_seconds=0))


class TestValidation:
    @pytest.mark.parametrize(("limit", "window"), [(0, 60), (5, 0), (-1, 10)])
    def test_rejects_non_positive_tiers(
        self, client: fakeredis.FakeRedis, keys: KeyBuilder, limit: int, window: int
    ) -> None:
        with pytest.raises(ValueError, match=">= 1"):
            SlidingWindowRateLimiter(client, keys, limit, window)

    def test_rejects_duplicate_windows(self, client: fakeredis.FakeRedis, keys: KeyBuilder) -> None:
        with pytest.raises(ValueError, match="distinct"):
            SlidingWindowRateLimiter(client, keys, 5, 60, extra_tiers=[RateLimitTier(10, 60)])

    def test_rejects_bad_name_and_empty_key(self, client: fakeredis.FakeRedis, keys: KeyBuilder) -> None:
        with pytest.raises(ValueError, match="limiter name"):
            SlidingWindowRateLimiter(client, keys, 5, 60, name="bad name")
        with pytest.raises(ValueError, match="non-empty"):
            SlidingWindowRateLimiter(client, keys, 5, 60).hit("")
