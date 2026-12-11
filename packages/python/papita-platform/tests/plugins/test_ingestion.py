"""Ingestion runner tests using neutral examples: a csv source, a json parser, a webhook sink."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest

from papita.plugins import (
    DeadLetter,
    ErrorStage,
    IngestionRunner,
    InMemoryDeadLetterSink,
    RawItem,
    RunResult,
)
from papita.plugins.deadletter import CARD_PLACEHOLDER, luhn_valid


def luhn_number(length: int = 16) -> str:
    body = "4" + "".join(str(secrets.randbelow(10)) for _ in range(length - 2))
    return next(body + d for d in "0123456789" if luhn_valid(body + d))


class CsvSource:
    """Yields one item per csv row (after the header) and records acknowledgements."""

    name = "csv-file"

    def __init__(self, text: str, *, fail_ack_for: set[str] | None = None) -> None:
        self._text = text
        self.acked: list[str] = []
        self.closed = False
        self._fail_ack_for = fail_ack_for or set()

    def fetch(self) -> Iterator[RawItem]:
        try:
            header, *rows = self._text.strip().splitlines()
            columns = header.split(",")
            for index, row in enumerate(rows):
                record = dict(zip(columns, row.split(","), strict=False))
                yield RawItem(
                    ref=f"row-{index}",
                    payload=json.dumps(record),
                    content_type="application/json",
                    metadata={"line": str(index + 2)},
                )
        finally:
            self.closed = True

    def acknowledge(self, item: RawItem) -> None:
        if item.ref in self._fail_ack_for:
            raise ConnectionError("ack endpoint unavailable")
        self.acked.append(item.ref)


class JsonParser:
    """Parses a json object; rows with ``"skip": "yes"`` are intentionally skipped."""

    def parse(self, item: RawItem) -> dict[str, Any] | None:
        data = json.loads(item.payload)
        if not isinstance(data, dict):
            raise TypeError("expected an object")
        if data.get("skip") == "yes":
            return None
        return data


@dataclass
class WebhookSink:
    """Collects what would be POSTed to a webhook; fails for configured refs."""

    fail_for: set[str] = field(default_factory=set)
    posted: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def persist(self, parsed: dict[str, Any], item: RawItem) -> None:
        if item.ref in self.fail_for:
            raise TimeoutError("webhook timed out")
        self.posted.append((item.ref, parsed))


def require_amount(record: dict[str, Any]) -> dict[str, Any]:
    if not record.get("amount", "").isdigit():
        raise ValueError("amount must be numeric")
    return {**record, "amount": int(record["amount"])}


CSV = "id,amount,skip\na,10,no\nb,20,yes\nc,x,no\nd,40,no\n"


def run(source: Any, **kwargs: Any) -> tuple[RunResult, WebhookSink, InMemoryDeadLetterSink]:
    sink = kwargs.pop("sink", WebhookSink())
    dead = kwargs.pop("dead_letters", InMemoryDeadLetterSink())
    runner = IngestionRunner(source, kwargs.pop("parser", JsonParser()), sink, dead_letters=dead, **kwargs)
    return runner.run(), sink, dead


class TestHappyPath:
    def test_counts_and_acks(self) -> None:
        source = CsvSource(CSV)
        result, sink, dead = run(source, validator=require_amount)
        assert (result.fetched, result.parsed, result.skipped, result.persisted) == (4, 3, 1, 2)
        assert result.dead_lettered == 1
        assert result.failed == 1
        assert [ref for ref, _ in sink.posted] == ["row-0", "row-3"]
        assert sink.posted[0][1]["amount"] == 10
        assert source.acked == ["row-0", "row-1", "row-2", "row-3"]
        assert source.closed
        assert result.errors_by_stage == {ErrorStage.VALIDATION: 1}
        assert not result.ok
        (letter,) = dead.letters
        assert letter.stage is ErrorStage.VALIDATION
        assert letter.ref == "row-2"
        assert letter.source == "csv-file"
        assert letter.metadata == {"line": "4"}

    def test_clean_run_is_ok(self) -> None:
        result, _, _ = run(CsvSource("id,amount\na,1\n"))
        assert result.ok


class TestErrorTaxonomy:
    def test_parse_error_is_dead_lettered_redacted_and_acked(self) -> None:
        card = luhn_number()

        class Source:
            def __init__(self) -> None:
                self.acked: list[str] = []

            def fetch(self) -> list[RawItem]:
                return [RawItem("bad", f"not json {card}"), RawItem("ok", '{"amount": "1"}')]

            def acknowledge(self, item: RawItem) -> None:
                self.acked.append(item.ref)

        source = Source()
        result, _sink, dead = run(source)
        assert result.errors_by_stage == {ErrorStage.PARSE: 1}
        assert result.persisted == 1
        assert source.acked == ["bad", "ok"]
        (letter,) = dead.letters
        assert card not in letter.payload
        assert CARD_PLACEHOLDER in letter.payload
        assert letter.error_type == "JSONDecodeError"
        assert result.errors[0].dead_lettered
        assert letter.payload_sha256 is None

    def test_dead_letter_digest_key_is_used(self) -> None:
        key = secrets.token_bytes(32)

        class Source:
            def fetch(self) -> list[RawItem]:
                return [RawItem("bad", "{")]

        _, _, dead = run(Source(), dead_letter_digest_key=key)
        (letter,) = dead.letters
        assert letter.payload_sha256 == hmac.new(key, b"{", hashlib.sha256).hexdigest()

    def test_persist_error_is_not_acknowledged_and_run_continues(self) -> None:
        source = CsvSource("id,amount\na,1\nb,2\nc,3\n")
        result, _sink, dead = run(source, sink=WebhookSink(fail_for={"row-1"}))
        assert result.persisted == 2
        assert "row-1" not in source.acked
        assert source.acked == ["row-0", "row-2"]
        assert result.errors_by_stage == {ErrorStage.PERSIST: 1}
        assert dead.letters == ()
        error = result.errors[0]
        assert (error.stage, error.ref, error.error_type) == (ErrorStage.PERSIST, "row-1", "TimeoutError")

    def test_ack_failure_is_recorded(self) -> None:
        source = CsvSource("id,amount\na,1\nb,2\n", fail_ack_for={"row-0"})
        result, _sink, _ = run(source)
        assert result.persisted == 2
        assert result.acknowledged == 1
        assert result.failed == 1
        assert result.errors_by_stage == {ErrorStage.ACK: 1}

    def test_ack_failure_after_dead_letter_not_double_counted(self) -> None:
        def reject_all(record: dict[str, Any]) -> dict[str, Any]:
            raise ValueError("rejected by business rule")

        source = CsvSource("id,amount\na,1\n", fail_ack_for={"row-0"})
        result, _, dead = run(source, validator=reject_all)
        assert result.failed == 1
        assert result.errors_by_stage == {ErrorStage.VALIDATION: 1, ErrorStage.ACK: 1}
        assert len(dead.letters) == 1

    def test_fetch_failure_aborts(self) -> None:
        class Source:
            def fetch(self) -> list[RawItem]:
                raise ConnectionError("source down")

        result, _, _ = run(Source())
        assert result.aborted
        assert result.fetched == 0
        assert result.errors_by_stage == {ErrorStage.FETCH: 1}
        assert result.errors[0].ref is None

    def test_iteration_failure_aborts_after_partial_progress(self) -> None:
        class Source:
            def fetch(self) -> Iterator[RawItem]:
                yield RawItem("one", '{"a": "1"}')
                raise OSError("stream reset")

        result, sink, _ = run(Source())
        assert result.aborted
        assert result.persisted == 1
        assert len(sink.posted) == 1

    def test_dead_letter_store_failure_keeps_item_unacknowledged(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        class BrokenDeadLetters:
            def write(self, letter: DeadLetter) -> None:
                raise RuntimeError("store down")

        source = CsvSource("id\n")
        source.fetch = lambda: iter([RawItem("bad", "{")])  # type: ignore[method-assign]
        result, _, _ = run(source, dead_letters=BrokenDeadLetters())
        assert source.acked == []
        assert result.dead_lettered == 0
        assert result.errors[0].dead_lettered is False
        assert "dead-letter write failed" in caplog.text

    def test_non_raw_item_and_missing_ref(self) -> None:
        class Source:
            def fetch(self) -> list[Any]:
                return ["not-an-item", RawItem("  ", "{}")]

        result, _, dead = run(Source())
        assert result.failed == 2
        assert result.errors_by_stage == {ErrorStage.VALIDATION: 2}
        assert [e.error_type for e in result.errors] == ["TypeError", "MissingItemRefError"]
        assert len(dead.letters) == 1

    def test_error_messages_are_redacted(self) -> None:
        token = "Bearer " + secrets.token_urlsafe(24)

        class Parser:
            def parse(self, item: RawItem) -> None:
                raise ValueError(f"upstream said {token}")

        result, _, _ = run(CsvSource("id\na\n"), parser=Parser())
        message = result.errors[0].message
        assert token not in message
        assert "[REDACTED]" in message


class TestLimits:
    def test_max_items_stops_and_closes_source(self) -> None:
        source = CsvSource("id\n" + "\n".join(f"r{i}" for i in range(10)))
        result, sink, _ = run(source, max_items=3)
        assert result.fetched == 3
        assert len(sink.posted) == 3
        assert source.closed

    def test_max_recorded_errors_bounds_list_not_counts(self) -> None:
        class Source:
            def fetch(self) -> list[RawItem]:
                return [RawItem(f"r{i}", "{") for i in range(5)]

        result, _, dead = run(Source(), max_recorded_errors=2)
        assert len(result.errors) == 2
        assert result.errors_by_stage == {ErrorStage.PARSE: 5}
        assert len(dead.letters) == 5

    @pytest.mark.parametrize(
        ("kwargs", "match"),
        [
            ({"max_items": 0}, "max_items"),
            ({"max_recorded_errors": -1}, "max_recorded"),
            ({"dead_letter_digest_key": b"short"}, "digest_key"),
        ],
    )
    def test_constructor_validation(self, kwargs: dict[str, Any], match: str) -> None:
        with pytest.raises(ValueError, match=match):
            IngestionRunner(
                CsvSource(CSV), JsonParser(), WebhookSink(), dead_letters=InMemoryDeadLetterSink(), **kwargs
            )


class TestAcknowledgement:
    def test_explicit_acknowledger_overrides_source(self) -> None:
        acked: list[str] = []

        class Ack:
            def acknowledge(self, item: RawItem) -> None:
                acked.append(item.ref)

        source = CsvSource("id\na\n")
        run(source, acknowledger=Ack())
        assert acked == ["row-0"]
        assert source.acked == []

    def test_source_without_ack_and_close_failure(self, caplog: pytest.LogCaptureFixture) -> None:
        class Iter:
            def __init__(self) -> None:
                self._items = iter([RawItem("a", "{}")])

            def __iter__(self) -> Iter:
                return self

            def __next__(self) -> RawItem:
                return next(self._items)

            def close(self) -> None:
                raise RuntimeError("close failed")

        class Source:
            def fetch(self) -> Iter:
                return Iter()

        result, _sink, _ = run(Source())
        assert result.persisted == 1
        assert result.acknowledged == 0
        assert "close failed (RuntimeError)" in caplog.text
