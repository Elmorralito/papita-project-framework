"""A polling loop with jittered sleeps, exponential backoff on failure and a clean stop.

Typical use is a worker process that calls one function periodically (an outbox relay, an
expiry scan, a projector)::

    worker = PollingWorker(scan_once, interval=30, jitter=0.2, max_backoff=600)
    signal.signal(signal.SIGTERM, lambda *_: worker.stop())
    worker.run()

Failures are logged with the exception *type* only: messages and tracebacks can carry
payloads or credentials, so they never reach the log.
"""

from __future__ import annotations

import logging
import math
import random
import threading
from collections.abc import Callable

_SYSTEM_RANDOM = random.SystemRandom()
_MAX_EXPONENT = 32

PollTask = Callable[[], object]
"""A zero-argument callable run once per tick; its return value is ignored by the worker."""


def _positive(value: float, name: str) -> float:
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return float(value)


class PollingWorker:
    """Run ``task`` every ``interval`` seconds until stopped.

    After ``n`` consecutive failures the base delay becomes ``interval * 2**n``, capped at
    ``max_backoff``; one success resets it. Every delay is then scaled by a random factor in
    ``[1 - jitter, 1 + jitter]`` (and capped at ``max_backoff`` again) so replicas drift apart.

    Args:
        task: Zero-argument callable executed once per tick.
        interval: Seconds between successful ticks.
        jitter: Relative jitter in ``[0, 1)``; ``0`` disables it.
        stop_event: Shared event that stops the loop; a private one is created if omitted.
        max_backoff: Upper bound for any delay, in seconds (must be ``>= interval``).
        sleep: Called with the delay between ticks. The default waits on ``stop_event`` so
            :meth:`stop` interrupts the sleep immediately.
        logger: Logger for failure/recovery records.
        name: Worker name included in log records.
        rng: Returns a float in ``[0, 1)``; injectable for deterministic tests.
    """

    def __init__(
        self,
        task: PollTask,
        *,
        interval: float = 5.0,
        jitter: float = 0.1,
        stop_event: threading.Event | None = None,
        max_backoff: float = 300.0,
        sleep: Callable[[float], object] | None = None,
        logger: logging.Logger | None = None,
        name: str = "polling-worker",
        rng: Callable[[], float] = _SYSTEM_RANDOM.random,
    ) -> None:
        if not callable(task):
            raise TypeError("task must be callable")
        self._interval = _positive(interval, "interval")
        self._max_backoff = _positive(max_backoff, "max_backoff")
        if self._max_backoff < self._interval:
            raise ValueError("max_backoff must be >= interval")
        if not math.isfinite(jitter) or not 0 <= jitter < 1:
            raise ValueError("jitter must be in [0, 1)")
        self._jitter = float(jitter)
        self._task = task
        self._stop = stop_event if stop_event is not None else threading.Event()
        self._sleep: Callable[[float], object] = sleep if sleep is not None else self._stop.wait
        self._logger = logger if logger is not None else logging.getLogger("papita.jobs.polling")
        self._name = name
        self._rng = rng
        self._failures = 0
        self._iterations = 0

    @property
    def stop_event(self) -> threading.Event:
        """The event that stops the loop."""
        return self._stop

    @property
    def stopped(self) -> bool:
        """True once :meth:`stop` was called or the shared event was set."""
        return self._stop.is_set()

    @property
    def consecutive_failures(self) -> int:
        """Failures since the last success."""
        return self._failures

    @property
    def iterations(self) -> int:
        """Ticks executed so far (successful or not)."""
        return self._iterations

    def stop(self) -> None:
        """Ask the loop to exit after the current tick; interrupts the default sleep."""
        self._stop.set()

    def next_delay(self) -> float:
        """Seconds to wait before the next tick, given the current failure streak."""
        base = min(self._max_backoff, self._interval * 2.0 ** min(self._failures, _MAX_EXPONENT))
        factor = 1.0 + self._jitter * (2.0 * self._rng() - 1.0)
        return min(self._max_backoff, max(0.0, base * factor))

    def run_once(self) -> bool:
        """Execute one tick; returns ``True`` on success, ``False`` if the task raised.

        ``Exception`` subclasses are caught and counted; ``BaseException`` (e.g.
        ``KeyboardInterrupt``) propagates.
        """
        self._iterations += 1
        failure: str | None = None
        try:
            self._task()
        except Exception as exc:  # noqa: BLE001 - one bad tick must not kill the worker
            failure = type(exc).__name__
        if failure is not None:
            self._failures += 1
            self._logger.warning(
                "polling task failed",
                extra={"worker": self._name, "error_type": failure, "consecutive_failures": self._failures},
            )
            return False
        if self._failures:
            self._logger.info(
                "polling task recovered", extra={"worker": self._name, "after_failures": self._failures}
            )
        self._failures = 0
        return True

    def run(self, *, max_iterations: int | None = None) -> int:
        """Loop until stopped (or ``max_iterations`` ticks ran); returns the ticks executed."""
        if max_iterations is not None and max_iterations < 1:
            raise ValueError("max_iterations must be >= 1")
        ran = 0
        while not self.stopped:
            self.run_once()
            ran += 1
            if self.stopped or (max_iterations is not None and ran >= max_iterations):
                break
            self._sleep(self.next_delay())
        return ran
