"""Transactional outbox: events are written with the domain change and relayed later."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    Uuid,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from papita.core import context
from papita.core.logging import redact

logger = logging.getLogger("papita.data.outbox")

_JSON = JSON().with_variant(JSONB(), "postgresql")

PENDING, SENT, DEAD = "pending", "sent", "dead"


def outbox_table(metadata: MetaData, name: str = "outbox_events") -> Table:
    """Outbox table definition."""
    return Table(
        name,
        metadata,
        Column("id", Uuid, primary_key=True, default=uuid.uuid4),
        Column("tenant_id", String(64), nullable=True),
        Column("topic", String(128), nullable=False),
        Column("payload", _JSON, nullable=False),
        Column("correlation_id", String(128), nullable=True),
        Column("status", String(16), nullable=False, default=PENDING),
        Column("attempts", Integer, nullable=False, default=0),
        Column("last_error", Text, nullable=True),
        Column("available_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
        Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
        Column("sent_at", DateTime(timezone=True), nullable=True),
        Index(f"ix_{name}_pending", "status", "available_at"),
    )


class OutboxWriter:
    """Adds events in the caller's transaction, stamped with the request context."""

    def __init__(self, session: Session, table: Table) -> None:
        self.session = session
        self.table = table

    def add(self, topic: str, payload: Mapping[str, Any], *, delay: timedelta | None = None) -> uuid.UUID:
        """Queue one event; returns its id."""
        event_id = uuid.uuid4()
        snap = context.snapshot()
        values: dict[str, Any] = {
            "id": event_id,
            "tenant_id": snap.get("tenant_id"),
            "topic": topic,
            "payload": dict(payload),
            "correlation_id": snap.get("correlation_id"),
            "status": PENDING,
            "attempts": 0,
        }
        if delay is not None:
            values["available_at"] = func.now() + delay
        self.session.execute(insert(self.table).values(**values))
        return event_id


@dataclass(frozen=True, slots=True)
class OutboxEvent:
    """An event handed to the publisher."""

    id: uuid.UUID
    tenant_id: str | None
    topic: str
    payload: Mapping[str, Any]
    correlation_id: str | None
    attempts: int


Publisher = Callable[[OutboxEvent], None]


def default_backoff(attempt: int) -> timedelta:
    """Exponential backoff capped at 15 minutes."""
    return timedelta(seconds=min(900, 2 ** min(attempt, 10)))


class OutboxRelay:
    """Claims pending events with ``FOR UPDATE SKIP LOCKED`` and publishes them.

    Safe to run in several replicas; publishers must be idempotent on ``event.id``
    (delivery is at-least-once).
    """

    def __init__(
        self,
        session_factory: Callable[[], Session],
        table: Table,
        publisher: Publisher,
        *,
        batch_size: int = 50,
        max_attempts: int = 10,
        backoff: Callable[[int], timedelta] = default_backoff,
    ) -> None:
        self.session_factory = session_factory
        self.table = table
        self.publisher = publisher
        self.batch_size = batch_size
        self.max_attempts = max_attempts
        self.backoff = backoff

    def relay_once(self, *, now: datetime | None = None) -> int:
        """Publish one batch; returns the number of events processed.

        Times come from the database clock (``now()``) unless ``now`` is given, so app and
        database clock skew cannot hide or prematurely release events.
        """
        t = self.table.c
        current: Any = now if now is not None else func.now()
        with self.session_factory() as session, session.begin():
            rows = (
                session.execute(
                    select(self.table)
                    .where(t.status == PENDING, t.available_at <= current)
                    .order_by(t.available_at, t.created_at)
                    .limit(self.batch_size)
                    .with_for_update(skip_locked=True)
                )
                .mappings()
                .all()
            )
            for row in rows:
                event = OutboxEvent(
                    id=row["id"],
                    tenant_id=row["tenant_id"],
                    topic=row["topic"],
                    payload=row["payload"],
                    correlation_id=row["correlation_id"],
                    attempts=row["attempts"],
                )
                with context.bind(correlation_id=event.correlation_id, tenant_id=event.tenant_id):
                    try:
                        self.publisher(event)
                    except Exception as exc:  # noqa: BLE001 - recorded and retried
                        attempts = event.attempts + 1
                        dead = attempts >= self.max_attempts
                        logger.warning(
                            "outbox publish failed",
                            extra={"event_id": str(event.id), "topic": event.topic, "dead": dead},
                        )
                        session.execute(
                            update(self.table)
                            .where(t.id == event.id)
                            .values(
                                attempts=attempts,
                                status=DEAD if dead else PENDING,
                                last_error=redact(f"{type(exc).__name__}: {exc}")[:1000],
                                available_at=current + self.backoff(attempts),
                            )
                        )
                        continue
                session.execute(
                    update(self.table)
                    .where(t.id == event.id)
                    .values(status=SENT, sent_at=current, attempts=event.attempts + 1, last_error=None)
                )
            return len(rows)
