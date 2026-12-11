from __future__ import annotations

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest

from papita.ai import (
    AIProviderError,
    AITimeoutError,
    RetryPolicy,
    UnsafeURLError,
    is_retryable,
    is_retryable_status,
    parse_retry_after,
)
from papita.ai.retry import retry_after_of


def status_error(status: int, headers: dict[str, str] | None = None) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://api.example.com/v1/chat/completions")
    response = httpx.Response(status, headers=headers, request=request)
    return httpx.HTTPStatusError("status", request=request, response=response)


def no_jitter(**kwargs: float) -> RetryPolicy:
    return RetryPolicy(random=lambda: 0.5, **kwargs)  # type: ignore[arg-type]


class TestClassification:
    @pytest.mark.parametrize(
        ("status", "expected"),
        [
            (408, True),
            (425, True),
            (429, True),
            (500, True),
            (502, True),
            (503, True),
            (599, True),
            (501, False),
            (505, False),
            (400, False),
            (401, False),
            (403, False),
            (404, False),
            (200, False),
        ],
    )
    def test_status(self, status: int, expected: bool) -> None:
        assert is_retryable_status(status) is expected

    @pytest.mark.parametrize(
        ("exc", "expected"),
        [
            (AITimeoutError(), True),
            (AIProviderError("x", retryable=True), True),
            (AIProviderError("x", status_code=401), False),
            (TimeoutError(), True),
            (ConnectionResetError(), True),
            (status_error(503), True),
            (status_error(400), False),
            (httpx.ReadTimeout("slow"), True),
            (httpx.ConnectError("refused"), True),
            (httpx.RemoteProtocolError("bad"), True),
            (UnsafeURLError("blocked"), False),
            (ValueError("bad input"), False),
        ],
    )
    def test_exceptions(self, exc: BaseException, expected: bool) -> None:
        assert is_retryable(exc) is expected


class TestRetryAfter:
    NOW = datetime(2030, 1, 1, tzinfo=UTC)

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (None, None),
            ("", None),
            ("  ", None),
            ("7", 7.0),
            (" 0 ", 0.0),
            ("\u00b2", None),
            ("-3", None),
            ("soon", None),
            ("1.5", None),
        ],
    )
    def test_parse(self, value: str | None, expected: float | None) -> None:
        assert parse_retry_after(value, now=self.NOW) == expected

    def test_http_date(self) -> None:
        future = format_datetime(self.NOW + timedelta(seconds=30), usegmt=True)
        past = format_datetime(self.NOW - timedelta(seconds=30), usegmt=True)
        assert parse_retry_after(future, now=self.NOW) == 30.0
        assert parse_retry_after(past, now=self.NOW) == 0.0
        assert parse_retry_after("Wed, 01 Jan 2030 00:00:10 -0000", now=self.NOW) == 10.0

    def test_retry_after_of(self) -> None:
        assert retry_after_of(AIProviderError("x", retry_after=4)) == 4.0
        assert retry_after_of(AIProviderError("x", retry_after=float("nan"))) is None
        assert retry_after_of(status_error(429, {"Retry-After": "9"})) == 9.0
        assert retry_after_of(ValueError()) is None


class TestPolicy:
    @pytest.mark.parametrize(
        "kwargs",
        [
            {"max_attempts": 0},
            {"max_attempts": 21},
            {"base_delay": -1},
            {"base_delay": 5, "max_delay": 1},
            {"jitter": 1.5},
            {"max_retry_after": -1},
        ],
    )
    def test_validation(self, kwargs: dict[str, float]) -> None:
        with pytest.raises(ValueError):
            RetryPolicy(**kwargs)  # type: ignore[arg-type]

    def test_exponential_backoff_with_cap(self) -> None:
        policy = no_jitter(base_delay=0.5, max_delay=4.0)
        assert [policy.backoff(n) for n in range(1, 6)] == [0.5, 1.0, 2.0, 4.0, 4.0]

    def test_jitter_bounds(self) -> None:
        low = RetryPolicy(base_delay=1, max_delay=10, jitter=0.5, random=lambda: 0.0)
        high = RetryPolicy(base_delay=1, max_delay=10, jitter=0.5, random=lambda: 0.999999)
        assert low.backoff(1) == 0.5
        assert 1.49 < high.backoff(1) <= 1.5

    def test_delay_for(self) -> None:
        policy = no_jitter(max_attempts=3, base_delay=1, max_delay=8, max_retry_after=20)
        assert policy.delay_for(1, AITimeoutError()) == 1.0
        assert policy.delay_for(3, AITimeoutError()) is None
        assert policy.delay_for(1, ValueError()) is None
        assert policy.delay_for(1, AIProviderError("x", retryable=True, retry_after=12)) == 12.0
        assert policy.delay_for(2, AIProviderError("x", retryable=True, retry_after=0)) == 2.0
        assert policy.delay_for(1, AIProviderError("x", retryable=True, retry_after=3600)) is None


class TestRun:
    async def test_retries_then_succeeds(self, caplog: pytest.LogCaptureFixture) -> None:
        sleeps: list[float] = []
        calls = 0

        async def sleep(seconds: float) -> None:
            sleeps.append(seconds)

        async def operation() -> str:
            nonlocal calls
            calls += 1
            if calls < 3:
                raise AITimeoutError()
            return "done"

        policy = no_jitter(max_attempts=3, base_delay=0.25, max_delay=1)
        assert await policy.run(operation, sleep=sleep, label="chat\nnewline") == "done"
        assert sleeps == [0.25, 0.5]
        assert "chat_newline" in caplog.text

    async def test_non_retryable_raises_immediately(self) -> None:
        sleeps: list[float] = []

        async def sleep(seconds: float) -> None:
            sleeps.append(seconds)

        async def operation() -> str:
            raise AIProviderError("denied", status_code=401)

        with pytest.raises(AIProviderError):
            await RetryPolicy().run(operation, sleep=sleep)
        assert sleeps == []

    async def test_exhaustion_reraises_last(self) -> None:
        async def sleep(seconds: float) -> None:
            return None

        async def operation() -> str:
            raise AITimeoutError("still slow")

        with pytest.raises(AITimeoutError, match="still slow"):
            await RetryPolicy(max_attempts=2).run(operation, sleep=sleep)

    def test_run_sync(self) -> None:
        sleeps: list[float] = []
        attempts = iter([ConnectionError(), ConnectionError(), None])

        def operation() -> int:
            error = next(attempts)
            if error is not None:
                raise error
            return 42

        assert no_jitter(base_delay=0.1).run_sync(operation, sleep=sleeps.append) == 42
        assert sleeps == [0.1, 0.2]

    def test_run_sync_non_retryable(self) -> None:
        def operation() -> int:
            raise KeyError("x")

        with pytest.raises(KeyError):
            RetryPolicy().run_sync(operation, sleep=lambda _: None)
