from __future__ import annotations

import logging
import secrets
import threading
from collections.abc import Callable

import pytest

import papita.jobs as jobs_pkg
from papita.jobs import PollingWorker


def _fixed(value: float) -> Callable[[], float]:
    return lambda: value


class Sleeper:
    """Records requested delays and stops the worker after ``limit`` sleeps."""

    def __init__(self, limit: int, stop: Callable[[], None] | None = None) -> None:
        self.delays: list[float] = []
        self.limit = limit
        self.stop = stop

    def __call__(self, delay: float) -> None:
        self.delays.append(delay)
        if len(self.delays) >= self.limit and self.stop is not None:
            self.stop()


def test_public_exports_resolve() -> None:
    for name in jobs_pkg.__all__:
        assert hasattr(jobs_pkg, name), name


class TestValidation:
    @pytest.mark.parametrize(
        "kwargs",
        [
            {"interval": 0},
            {"interval": float("inf")},
            {"max_backoff": -1},
            {"interval": 10, "max_backoff": 5},
            {"jitter": 1.0},
            {"jitter": -0.1},
            {"jitter": float("nan")},
        ],
    )
    def test_rejects_bad_parameters(self, kwargs: dict[str, float]) -> None:
        with pytest.raises(ValueError):
            PollingWorker(lambda: None, **kwargs)

    def test_task_must_be_callable(self) -> None:
        with pytest.raises(TypeError):
            PollingWorker("nope")  # type: ignore[arg-type]

    def test_max_iterations_must_be_positive(self) -> None:
        with pytest.raises(ValueError):
            PollingWorker(lambda: None).run(max_iterations=0)


class TestDelays:
    def test_jitter_bounds(self) -> None:
        low = PollingWorker(lambda: None, interval=10, jitter=0.2, rng=_fixed(0.0))
        high = PollingWorker(lambda: None, interval=10, jitter=0.2, rng=_fixed(0.999999))
        mid = PollingWorker(lambda: None, interval=10, jitter=0.2, rng=_fixed(0.5))
        none = PollingWorker(lambda: None, interval=10, jitter=0.0)
        assert low.next_delay() == pytest.approx(8.0)
        assert high.next_delay() == pytest.approx(12.0, rel=1e-5)
        assert mid.next_delay() == pytest.approx(10.0)
        assert none.next_delay() == 10.0

    def test_default_rng_stays_in_range(self) -> None:
        worker = PollingWorker(lambda: None, interval=10, jitter=0.5)
        for _ in range(50):
            assert 5.0 <= worker.next_delay() <= 15.0

    def test_exponential_backoff_is_capped_and_resets(self) -> None:
        outcomes = [False, False, False, False, False, False, True]

        def task() -> None:
            if not outcomes.pop(0):
                raise ConnectionError("down")

        worker = PollingWorker(task, interval=1, jitter=0.0, max_backoff=20)
        delays = []
        for _ in range(7):
            worker.run_once()
            delays.append(worker.next_delay())
        assert delays == [2.0, 4.0, 8.0, 16.0, 20.0, 20.0, 1.0]
        assert worker.consecutive_failures == 0

    def test_jitter_never_exceeds_max_backoff(self) -> None:
        worker = PollingWorker(lambda: 1 / 0, interval=1, jitter=0.5, max_backoff=4, rng=_fixed(0.999))
        for _ in range(10):
            worker.run_once()
        assert worker.next_delay() == 4.0

    def test_huge_failure_streak_does_not_overflow(self) -> None:
        worker = PollingWorker(lambda: 1 / 0, interval=1, jitter=0.0, max_backoff=60)
        worker._failures = 10_000
        assert worker.next_delay() == 60.0


class TestRunLoop:
    def test_run_once_success_and_failure(self) -> None:
        calls: list[int] = []
        ok = PollingWorker(lambda: calls.append(1))
        assert ok.run_once() is True
        assert ok.iterations == 1
        bad = PollingWorker(lambda: 1 / 0)
        assert bad.run_once() is False
        assert bad.consecutive_failures == 1

    def test_failures_logged_without_payload(self, caplog: pytest.LogCaptureFixture) -> None:
        marker = secrets.token_hex(8)
        outcomes = [False, True]

        def task() -> None:
            if not outcomes.pop(0):
                raise ValueError(f"payload {marker}")

        logger = logging.getLogger("tests.jobs.polling")
        worker = PollingWorker(task, logger=logger, name="scanner")
        with caplog.at_level(logging.INFO, logger="tests.jobs.polling"):
            worker.run_once()
            worker.run_once()
        failed, recovered = caplog.records
        assert failed.levelno == logging.WARNING
        assert failed.error_type == "ValueError"  # type: ignore[attr-defined]
        assert failed.worker == "scanner"  # type: ignore[attr-defined]
        assert failed.consecutive_failures == 1  # type: ignore[attr-defined]
        assert failed.exc_info is None
        assert recovered.after_failures == 1  # type: ignore[attr-defined]
        assert marker not in caplog.text

    def test_base_exceptions_propagate(self) -> None:
        def task() -> None:
            raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            PollingWorker(task).run_once()

    def test_run_until_stopped_with_jittered_sleeps(self) -> None:
        calls: list[int] = []
        worker = PollingWorker(lambda: calls.append(1), interval=2, jitter=0.25, rng=_fixed(0.0))
        sleeper = Sleeper(3, stop=worker.stop)
        worker._sleep = sleeper
        assert worker.run() == 3
        assert len(calls) == 3
        assert sleeper.delays == [1.5, 1.5, 1.5]
        assert worker.stopped

    def test_run_backs_off_after_errors(self) -> None:
        worker = PollingWorker(lambda: 1 / 0, interval=1, jitter=0.0, max_backoff=8)
        sleeper = Sleeper(5, stop=worker.stop)
        worker._sleep = sleeper
        worker.run()
        assert sleeper.delays == [2.0, 4.0, 8.0, 8.0, 8.0]

    def test_max_iterations_skips_trailing_sleep(self) -> None:
        sleeper = Sleeper(100)
        worker = PollingWorker(lambda: None, sleep=sleeper)
        assert worker.run(max_iterations=3) == 3
        assert len(sleeper.delays) == 2

    def test_pre_set_stop_event_runs_nothing(self) -> None:
        event = threading.Event()
        event.set()
        calls: list[int] = []
        worker = PollingWorker(lambda: calls.append(1), stop_event=event)
        assert worker.stop_event is event
        assert worker.run() == 0
        assert calls == []

    def test_stop_from_task_ends_loop_without_sleeping(self) -> None:
        sleeper = Sleeper(100)
        holder: list[PollingWorker] = []

        def stop_self() -> None:
            holder[0].stop()

        worker = PollingWorker(stop_self, sleep=sleeper)
        holder.append(worker)
        assert worker.run() == 1
        assert sleeper.delays == []

    def test_default_sleep_is_interrupted_by_stop(self) -> None:
        worker = PollingWorker(lambda: None, interval=3600, jitter=0.0, max_backoff=3600)
        thread = threading.Thread(target=worker.run, daemon=True)
        thread.start()
        while worker.iterations == 0:
            thread.join(0.01)
        worker.stop()
        thread.join(5)
        assert not thread.is_alive()
        assert worker.iterations == 1
