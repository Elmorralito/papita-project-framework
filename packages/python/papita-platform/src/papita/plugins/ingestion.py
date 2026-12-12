"""Ingestion ports and a per-item fault-isolating runner.

The runner drives ``fetch -> parse -> validate -> persist -> acknowledge`` for each
item a :class:`Source` yields. Persistence is a port (:class:`Sink`), so the runner
knows nothing about databases. Failure semantics:

* **FETCH** - the source itself failed (``fetch()`` raised, or iteration raised).
  The run stops and the partial :class:`RunResult` is returned with ``aborted=True``.
* **PARSE / VALIDATION** - the item can never succeed as-is: it is dead-lettered
  (redacted) and, only if the dead-letter write succeeded, acknowledged so the source
  stops redelivering it.
* **PERSIST** - possibly transient: recorded, *not* acknowledged, so the source
  redelivers it on a later run.
* **ACK** - recorded; the item already persisted, so the sink must be idempotent on
  :attr:`RawItem.ref`.

An error on one item never stops the run (except FETCH).
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from papita.plugins.deadletter import (
    DeadLetter,
    DeadLetterSink,
    ErrorStage,
    redact_text,
    safe_error_message,
    validate_digest_key,
)

logger = logging.getLogger(__name__)

DEFAULT_MAX_RECORDED_ERRORS = 1000
_END = object()


@dataclass(frozen=True, slots=True)
class RawItem:
    """One unparsed unit of input produced by a :class:`Source`.

    Attributes:
        ref: Stable, source-unique identifier used for idempotency and acknowledgement.
        payload: Raw content (text or bytes).
        content_type: Optional media type, e.g. ``"text/csv"``.
        metadata: Small non-secret string attributes (file name, offset, ...).
    """

    ref: str
    payload: str | bytes
    content_type: str | None = None
    metadata: Mapping[str, str] = field(default_factory=dict)


@runtime_checkable
class Source(Protocol):
    """Produces raw items, e.g. a csv-file source or a polling HTTP source."""

    def fetch(self) -> Iterable[RawItem]:
        """Return (or lazily yield) the items available for this run."""
        ...


class Parser[P](Protocol):
    """Turns a raw item into a parsed model, e.g. a json parser."""

    def parse(self, item: RawItem) -> P | None:
        """Parse ``item``; return ``None`` to intentionally skip it (it is acknowledged)."""
        ...


class Sink[P](Protocol):
    """Persists parsed models, e.g. a database repository or a webhook sink."""

    def persist(self, parsed: P, item: RawItem) -> None:
        """Persist ``parsed``; must be idempotent on ``item.ref``."""
        ...


@runtime_checkable
class Acknowledger(Protocol):
    """Confirms an item to its source so it is not delivered again."""

    def acknowledge(self, item: RawItem) -> None:
        """Acknowledge ``item`` at the source."""
        ...


type Validator[P] = Callable[[P], P]
"""Business validation hook: return the (possibly normalised) model or raise."""


class MissingItemRefError(ValueError):
    """The item has no usable ``ref``; it cannot be ingested idempotently."""


@dataclass(frozen=True, slots=True)
class ItemError:
    """One recorded failure; ``message`` is redacted and bounded."""

    stage: ErrorStage
    ref: str | None
    error_type: str
    message: str
    dead_lettered: bool = False


@dataclass(frozen=True, slots=True)
class RunResult:
    """Outcome of one :meth:`IngestionRunner.run`.

    ``failed`` counts items that recorded at least one error. ``errors`` holds at most
    ``max_recorded_errors`` entries; ``errors_by_stage`` is always complete.
    """

    fetched: int = 0
    parsed: int = 0
    skipped: int = 0
    persisted: int = 0
    acknowledged: int = 0
    dead_lettered: int = 0
    failed: int = 0
    aborted: bool = False
    errors: tuple[ItemError, ...] = ()
    errors_by_stage: Mapping[ErrorStage, int] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        """True when the run completed without any error."""
        return not self.aborted and not self.errors_by_stage


@dataclass
class _Tally:
    fetched: int = 0
    parsed: int = 0
    skipped: int = 0
    persisted: int = 0
    acknowledged: int = 0
    dead_lettered: int = 0
    failed: int = 0
    aborted: bool = False
    errors: list[ItemError] = field(default_factory=list)
    by_stage: Counter[ErrorStage] = field(default_factory=Counter)

    def freeze(self) -> RunResult:
        return RunResult(
            fetched=self.fetched,
            parsed=self.parsed,
            skipped=self.skipped,
            persisted=self.persisted,
            acknowledged=self.acknowledged,
            dead_lettered=self.dead_lettered,
            failed=self.failed,
            aborted=self.aborted,
            errors=tuple(self.errors),
            errors_by_stage=dict(self.by_stage),
        )


class IngestionRunner[P]:
    """Run ``fetch -> parse -> validate -> persist -> acknowledge`` with per-item isolation.

    Args:
        source: Item producer.
        parser: Item parser.
        sink: Persistence port.
        validator: Optional business validation applied after parsing.
        dead_letters: Where unparseable/invalid items are recorded (redacted).
        acknowledger: Explicit acknowledger; defaults to ``source`` when it
            implements :class:`Acknowledger`, otherwise acknowledgement is skipped.
        max_items: Stop after this many fetched items (the source is closed early).
        max_recorded_errors: Bound on :attr:`RunResult.errors` to cap memory.
        dead_letter_digest_key: Deployment secret passed to :meth:`DeadLetter.build`
            as ``digest_key``; without it dead letters carry no payload digest.
    """

    def __init__(
        self,
        source: Source,
        parser: Parser[P],
        sink: Sink[P],
        *,
        dead_letters: DeadLetterSink,
        validator: Validator[P] | None = None,
        acknowledger: Acknowledger | None = None,
        max_items: int | None = None,
        max_recorded_errors: int = DEFAULT_MAX_RECORDED_ERRORS,
        dead_letter_digest_key: bytes | None = None,
    ) -> None:
        if max_items is not None and max_items < 1:
            raise ValueError("max_items must be positive")
        if max_recorded_errors < 0:
            raise ValueError("max_recorded_errors must not be negative")
        validate_digest_key(dead_letter_digest_key)
        self._digest_key = dead_letter_digest_key
        self._source = source
        self._parser = parser
        self._sink = sink
        self._validator = validator
        self._dead_letters = dead_letters
        if acknowledger is None and isinstance(source, Acknowledger):
            acknowledger = source
        self._acknowledger = acknowledger
        self._max_items = max_items
        self._max_errors = max_recorded_errors
        name = getattr(source, "name", None)
        self._source_name = name if isinstance(name, str) else type(source).__name__

    def run(self) -> RunResult:
        """Process every available item and return the tallied result."""
        tally = _Tally()
        iterator: Iterator[object] | None = None
        try:
            iterator = iter(self._source.fetch())
        except Exception as exc:  # noqa: BLE001 - the source is an untrusted plugin
            self._abort(tally, exc)
        try:
            while iterator is not None and (self._max_items is None or tally.fetched < self._max_items):
                item = self._next(iterator, tally)
                if item is _END:
                    break
                tally.fetched += 1
                self._process(item, tally)
        finally:
            self._close(iterator)
        result = tally.freeze()
        logger.info(
            "ingestion run source=%s fetched=%d persisted=%d skipped=%d dead_lettered=%d failed=%d "
            "aborted=%s",
            self._source_name,
            result.fetched,
            result.persisted,
            result.skipped,
            result.dead_lettered,
            result.failed,
            result.aborted,
        )
        return result

    def _next(self, iterator: Iterator[object], tally: _Tally) -> object:
        try:
            return next(iterator)
        except StopIteration:
            return _END
        except Exception as exc:  # noqa: BLE001 - the source is an untrusted plugin
            self._abort(tally, exc)
            return _END

    def _abort(self, tally: _Tally, exc: Exception) -> None:
        tally.aborted = True
        self._error(tally, ErrorStage.FETCH, None, exc)

    def _close(self, iterator: Iterator[object] | None) -> None:
        close = getattr(iterator, "close", None)
        if not callable(close):
            return
        try:
            close()
        except Exception as exc:  # noqa: BLE001 - cleanup must not mask the result
            logger.warning("source %s close failed (%s)", self._source_name, type(exc).__name__)

    def _process(self, item: object, tally: _Tally) -> None:
        if not isinstance(item, RawItem):
            tally.failed += 1
            self._error(tally, ErrorStage.VALIDATION, None, TypeError("source yielded a non-RawItem"))
            return
        if not isinstance(item.ref, str) or not item.ref.strip():
            self._dead_letter(item, tally, ErrorStage.VALIDATION, MissingItemRefError("item ref is empty"))
            return
        try:
            parsed = self._parser.parse(item)
        except Exception as exc:  # noqa: BLE001 - parsers are untrusted plugins
            self._dead_letter(item, tally, ErrorStage.PARSE, exc)
            return
        if parsed is None:
            tally.skipped += 1
            self._acknowledge(item, tally, count_failure=True)
            return
        tally.parsed += 1
        if self._validator is not None:
            try:
                parsed = self._validator(parsed)
            except Exception as exc:  # noqa: BLE001 - validation hooks are app code
                self._dead_letter(item, tally, ErrorStage.VALIDATION, exc)
                return
        try:
            self._sink.persist(parsed, item)
        except Exception as exc:  # noqa: BLE001 - sinks wrap arbitrary storage
            tally.failed += 1
            self._error(tally, ErrorStage.PERSIST, item.ref, exc)
            return
        tally.persisted += 1
        self._acknowledge(item, tally, count_failure=True)

    def _dead_letter(self, item: RawItem, tally: _Tally, stage: ErrorStage, exc: Exception) -> None:
        tally.failed += 1
        ref = item.ref if isinstance(item.ref, str) else ""
        try:
            letter = DeadLetter.build(
                ref=ref,
                stage=stage,
                error=exc,
                payload=item.payload,
                source=self._source_name,
                content_type=item.content_type,
                metadata=item.metadata,
                digest_key=self._digest_key,
            )
            self._dead_letters.write(letter)
        except Exception as dlq_exc:  # noqa: BLE001 - the dead-letter store may be down
            logger.error(  # noqa: TRY400 - tracebacks may embed payload data
                "dead-letter write failed source=%s ref=%s (%s)",
                self._source_name,
                redact_text(ref)[:256],
                type(dlq_exc).__name__,
            )
            self._error(tally, stage, ref, exc, dead_lettered=False)
            return
        tally.dead_lettered += 1
        self._error(tally, stage, ref, exc, dead_lettered=True)
        self._acknowledge(item, tally, count_failure=False)

    def _acknowledge(self, item: RawItem, tally: _Tally, *, count_failure: bool) -> None:
        if self._acknowledger is None:
            return
        try:
            self._acknowledger.acknowledge(item)
        except Exception as exc:  # noqa: BLE001 - acknowledgers talk to external systems
            if count_failure:
                tally.failed += 1
            self._error(tally, ErrorStage.ACK, item.ref, exc)
            return
        tally.acknowledged += 1

    def _error(
        self,
        tally: _Tally,
        stage: ErrorStage,
        ref: str | None,
        exc: BaseException,
        *,
        dead_lettered: bool = False,
    ) -> None:
        safe_ref = redact_text(ref)[:256] if ref is not None else None
        tally.by_stage[stage] += 1
        if len(tally.errors) < self._max_errors:
            tally.errors.append(
                ItemError(
                    stage=stage,
                    ref=safe_ref,
                    error_type=type(exc).__name__,
                    message=safe_error_message(exc),
                    dead_lettered=dead_lettered,
                )
            )
        logger.warning(
            "ingestion %s error source=%s ref=%s (%s)",
            stage.value,
            self._source_name,
            safe_ref,
            type(exc).__name__,
        )
