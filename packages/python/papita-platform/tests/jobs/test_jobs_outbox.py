from __future__ import annotations

import subprocess
import sys
import threading
from typing import Any

import pytest

from papita.core._optional import MissingExtraError
from papita.jobs import build_outbox_relay, run_outbox_relay


class FakeRelay:
    def __init__(self, results: list[int | Exception], batch_size: int | None = 2) -> None:
        self.results = results
        self.calls = 0
        if batch_size is not None:
            self.batch_size = batch_size

    def relay_once(self) -> int:
        self.calls += 1
        result = self.results.pop(0) if self.results else 0
        if isinstance(result, Exception):
            raise result
        return result


class TestRunOutboxRelay:
    def test_drains_full_batches_within_a_tick(self) -> None:
        relay = FakeRelay([2, 2, 1, 0])
        assert run_outbox_relay(relay, max_iterations=1) == 5
        assert relay.calls == 3

    def test_drain_is_bounded_per_tick(self) -> None:
        relay = FakeRelay([2] * 10)
        assert run_outbox_relay(relay, max_batches_per_tick=3, max_iterations=1) == 6
        assert relay.calls == 3

    def test_without_batch_size_one_call_per_tick(self) -> None:
        relay = FakeRelay([5, 5], batch_size=None)
        assert run_outbox_relay(relay, max_iterations=1) == 5
        assert relay.calls == 1

    def test_runs_until_stop_event_and_backs_off(self) -> None:
        stop = threading.Event()
        delays: list[float] = []

        def sleep(delay: float) -> None:
            delays.append(delay)
            if len(delays) == 3:
                stop.set()

        relay = FakeRelay([ConnectionError("db down"), ConnectionError("db down"), 1])
        total = run_outbox_relay(relay, interval=1, jitter=0.0, max_backoff=30, stop_event=stop, sleep=sleep)
        assert total == 1
        assert delays == [2.0, 4.0, 1.0]
        assert relay.calls == 3

    def test_stop_during_drain(self) -> None:
        stop = threading.Event()

        class StoppingRelay(FakeRelay):
            def relay_once(self) -> int:
                stop.set()
                return super().relay_once()

        relay = StoppingRelay([2, 2, 2])
        assert run_outbox_relay(relay, stop_event=stop) == 2
        assert relay.calls == 1

    def test_validates_batches_per_tick(self) -> None:
        with pytest.raises(ValueError):
            run_outbox_relay(FakeRelay([]), max_batches_per_tick=0)


class TestBuildOutboxRelay:
    def test_missing_sqlalchemy_extra(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setitem(sys.modules, "papita.data.outbox", None)
        with pytest.raises(MissingExtraError, match=r"papita-platform\[sqlalchemy\]"):
            build_outbox_relay(object(), object(), lambda event: None)

    def test_jobs_import_does_not_load_optional_dependencies(self) -> None:
        code = (
            "import sys\n"
            "sys.modules['sqlalchemy'] = None\n"
            "sys.modules['hatchet_sdk'] = None\n"
            "import papita.jobs\n"
            "loaded = [m for m in ('papita.data', 'sqlalchemy', 'hatchet_sdk') if sys.modules.get(m)]\n"
            "assert not loaded, loaded\n"
        )
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)  # noqa: S603 - fixed interpreter and code
        assert result.returncode == 0, result.stderr

    def test_end_to_end_with_sqlite(self) -> None:
        sa = pytest.importorskip("sqlalchemy")
        from sqlalchemy.orm import Session

        from papita.data.outbox import SENT, OutboxEvent, OutboxWriter, outbox_table

        engine = sa.create_engine("sqlite://")
        metadata = sa.MetaData()
        table = outbox_table(metadata)
        metadata.create_all(engine)
        with Session(engine) as session, session.begin():
            writer = OutboxWriter(session, table)
            for i in range(3):
                writer.add("item.created", {"n": i})

        published: list[OutboxEvent] = []
        relay = build_outbox_relay(lambda: Session(engine), table, published.append, batch_size=2)
        assert run_outbox_relay(relay, max_iterations=1) == 3
        assert sorted(e.payload["n"] for e in published) == [0, 1, 2]
        with engine.connect() as conn:
            statuses: list[Any] = list(conn.execute(sa.select(table.c.status)).scalars())
        assert statuses == [SENT] * 3
