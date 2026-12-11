"""Bounded exponential backoff with jitter for AI provider calls.

Only errors classified as transient are retried: timeouts, connection failures, HTTP
408/425/429 and 5xx (except 501/505, which are permanent). Authentication, validation
and SSRF errors are never retried. ``Retry-After`` is honoured when it is sane; when the
provider asks to wait longer than ``max_retry_after`` the error is raised instead of
hammering the provider or blocking the caller.
"""

from __future__ import annotations

import asyncio
import logging
import math
import random
import re
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from papita.ai.errors import AIProviderError

logger = logging.getLogger(__name__)

_SAFE_LABEL = re.compile(r"[^A-Za-z0-9_.:-]")
_SYSTEM_RANDOM = random.SystemRandom()


def is_retryable_status(status_code: int) -> bool:
    """True for HTTP statuses worth retrying (408, 425, 429 and transient 5xx)."""
    if status_code in (408, 425, 429):
        return True
    return 500 <= status_code <= 599 and status_code not in (501, 505)


def is_retryable(exc: BaseException) -> bool:
    """Default classifier: transient provider, timeout and connection errors only."""
    if isinstance(exc, AIProviderError):
        return exc.retryable
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    httpx = sys.modules.get("httpx")
    if httpx is not None:
        if isinstance(exc, httpx.HTTPStatusError):
            return is_retryable_status(exc.response.status_code)
        if isinstance(exc, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)):
            return True
    return False


def parse_retry_after(value: str | None, *, now: datetime | None = None) -> float | None:
    """Parse a ``Retry-After`` header (delta-seconds or HTTP-date) into seconds.

    Returns ``None`` for missing, malformed, negative or non-finite values.
    """
    if value is None or not value.strip():
        return None
    raw = value.strip()
    if raw.isascii() and raw.isdigit():
        return float(raw)
    try:
        when = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    seconds = (when - (now or datetime.now(UTC))).total_seconds()
    return max(0.0, seconds) if math.isfinite(seconds) else None


def retry_after_of(exc: BaseException) -> float | None:
    """Seconds requested by the provider for ``exc``, if any."""
    value = getattr(exc, "retry_after", None)
    if isinstance(value, (int, float)) and math.isfinite(value) and value >= 0:
        return float(value)
    httpx = sys.modules.get("httpx")
    if httpx is not None and isinstance(exc, httpx.HTTPStatusError):
        header: str | None = exc.response.headers.get("Retry-After")
        return parse_retry_after(header)
    return None


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Exponential backoff ``base_delay * 2**(attempt-1)`` capped at ``max_delay``.

    Args:
        max_attempts: Total attempts including the first (1 disables retries).
        base_delay: Delay before the first retry, in seconds.
        max_delay: Cap for computed backoff.
        jitter: Relative spread in ``[0, 1]``; the delay is scaled by a random factor
            in ``[1 - jitter, 1 + jitter]`` (then capped).
        retry_on: Classifier deciding whether an exception is transient.
        max_retry_after: Longest ``Retry-After`` honoured; longer requests stop retrying.
        random: Source of uniform ``[0, 1)`` floats (injectable for tests).
    """

    max_attempts: int = 3
    base_delay: float = 0.5
    max_delay: float = 8.0
    jitter: float = 0.25
    retry_on: Callable[[BaseException], bool] = field(default=is_retryable, compare=False)
    max_retry_after: float = 30.0
    random: Callable[[], float] = field(default=_SYSTEM_RANDOM.random, compare=False, repr=False)

    def __post_init__(self) -> None:
        if not 1 <= self.max_attempts <= 20:
            raise ValueError("max_attempts must be within [1, 20]")
        if self.base_delay < 0 or self.max_delay < self.base_delay:
            raise ValueError("delays must satisfy 0 <= base_delay <= max_delay")
        if not 0.0 <= self.jitter <= 1.0:
            raise ValueError("jitter must be within [0, 1]")
        if self.max_retry_after < 0:
            raise ValueError("max_retry_after must not be negative")

    def backoff(self, attempt: int) -> float:
        """Jittered backoff before retry number ``attempt`` (1-based)."""
        raw = min(self.base_delay * math.pow(2.0, max(0, attempt - 1)), self.max_delay)
        factor = 1.0 + self.jitter * (2.0 * self.random() - 1.0)
        return min(max(0.0, raw * factor), self.max_delay)

    def delay_for(self, attempt: int, exc: BaseException) -> float | None:
        """Delay before retrying after ``exc``, or ``None`` when it must not be retried."""
        if attempt >= self.max_attempts or not self.retry_on(exc):
            return None
        delay = self.backoff(attempt)
        retry_after = retry_after_of(exc)
        if retry_after is None:
            return delay
        if retry_after > self.max_retry_after:
            return None
        return max(retry_after, delay)

    async def run[T](
        self,
        operation: Callable[[], Awaitable[T]],
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        label: str = "ai-call",
    ) -> T:
        """Await ``operation`` with retries; re-raises the last error."""
        attempt = 1
        while True:
            try:
                return await operation()
            except Exception as exc:
                delay = self.delay_for(attempt, exc)
                if delay is None:
                    raise
                self._log(label, attempt, exc, delay)
            await sleep(delay)
            attempt += 1

    def run_sync[T](
        self,
        operation: Callable[[], T],
        *,
        sleep: Callable[[float], None] = time.sleep,
        label: str = "ai-call",
    ) -> T:
        """Synchronous variant of :meth:`run`."""
        attempt = 1
        while True:
            try:
                return operation()
            except Exception as exc:
                delay = self.delay_for(attempt, exc)
                if delay is None:
                    raise
                self._log(label, attempt, exc, delay)
            sleep(delay)
            attempt += 1

    def _log(self, label: str, attempt: int, exc: BaseException, delay: float) -> None:
        logger.warning(
            "transient failure on %s (attempt %d/%d, %s); retrying in %.2fs",
            _SAFE_LABEL.sub("_", label)[:64],
            attempt,
            self.max_attempts,
            type(exc).__name__,
            delay,
        )
