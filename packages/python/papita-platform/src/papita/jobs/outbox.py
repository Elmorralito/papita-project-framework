"""Run :class:`papita.data.outbox.OutboxRelay` as a polling worker.

``papita.data`` (extra ``sqlalchemy``) is imported only by :func:`build_outbox_relay`, so this
module loads without SQLAlchemy; :func:`run_outbox_relay` accepts any object with a
compatible ``relay_once()``.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol

from papita.core._optional import require
from papita.jobs.polling import PollingWorker

if TYPE_CHECKING:
    from papita.data.outbox import OutboxRelay


class RelayLike(Protocol):
    """What the worker needs from a relay: one batch per call, returning the events processed."""

    def relay_once(self) -> int:
        """Process one batch; return how many events were handled."""
        ...


def build_outbox_relay(session_factory: Any, table: Any, publisher: Any, **options: Any) -> OutboxRelay:
    """Construct :class:`papita.data.outbox.OutboxRelay`, importing it lazily.

    Raises:
        papita.core._optional.MissingExtraError: SQLAlchemy is not installed.
    """
    outbox = require("papita.data.outbox", extra="sqlalchemy")
    relay: OutboxRelay = outbox.OutboxRelay(session_factory, table, publisher, **options)
    return relay


def _drain(
    relay: RelayLike, stop: threading.Event, max_batches: int, counter: list[int]
) -> Callable[[], None]:
    """Tick body: keep relaying while full batches come back, up to ``max_batches`` per tick."""
    batch_size = getattr(relay, "batch_size", None)

    def tick() -> None:
        for _ in range(max_batches):
            processed = relay.relay_once()
            counter[0] += processed
            if not isinstance(batch_size, int) or processed < batch_size or stop.is_set():
                return

    return tick


def run_outbox_relay(
    relay: RelayLike,
    *,
    interval: float = 2.0,
    stop_event: threading.Event | None = None,
    jitter: float = 0.1,
    max_backoff: float = 60.0,
    max_batches_per_tick: int = 10,
    sleep: Callable[[float], object] | None = None,
    logger: logging.Logger | None = None,
    max_iterations: int | None = None,
) -> int:
    """Relay outbox events until ``stop_event`` is set; returns the total events processed.

    Each tick calls ``relay.relay_once()`` and, while it returns a full batch (``relay.batch_size``),
    calls it again immediately, at most ``max_batches_per_tick`` times. Database or publisher
    outages back off exponentially up to ``max_backoff`` (see :class:`PollingWorker`).
    """
    if max_batches_per_tick < 1:
        raise ValueError("max_batches_per_tick must be >= 1")
    stop = stop_event if stop_event is not None else threading.Event()
    counter = [0]
    worker = PollingWorker(
        _drain(relay, stop, max_batches_per_tick, counter),
        interval=interval,
        jitter=jitter,
        stop_event=stop,
        max_backoff=max_backoff,
        sleep=sleep,
        logger=logger if logger is not None else logging.getLogger("papita.jobs.outbox"),
        name="outbox-relay",
    )
    worker.run(max_iterations=max_iterations)
    return counter[0]
