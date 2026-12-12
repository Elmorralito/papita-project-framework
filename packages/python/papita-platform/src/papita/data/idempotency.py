"""PostgreSQL idempotency store: the stored response commits with the domain write.

``begin`` takes a transaction-scoped advisory lock on the scope without waiting: while
another transaction holds it, a concurrent duplicate gets 409 ``IDEMPOTENCY_IN_PROGRESS``
(ADR-0006); once that transaction commits, a retry replays the stored response.
"""

from __future__ import annotations

import hashlib
import struct
from datetime import datetime, timedelta

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    delete,
    func,
    insert,
    select,
    text,
    tuple_,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from papita.core.idempotency import (
    IdempotencyInProgressError,
    IdempotencyKeyReusedError,
    IdempotencyScope,
    StoredResponse,
)
from papita.data.base import utcnow

_JSON = JSON().with_variant(JSONB(), "postgresql")


def idempotency_table(metadata: MetaData, name: str = "idempotency_keys") -> Table:
    """Table definition (add it to your Alembic metadata; RLS optional — rows are scoped)."""
    return Table(
        name,
        metadata,
        Column("tenant_id", String(64), nullable=False),
        Column("principal_id", String(128), nullable=False),
        Column("method", String(8), nullable=False),
        Column("route", String(256), nullable=False),
        Column("key", String(128), nullable=False),
        Column("request_hash", String(64), nullable=False),
        Column("status_code", Integer, nullable=False),
        Column("response_body", _JSON, nullable=True),
        Column("response_headers", _JSON, nullable=True),
        Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
        Column("expires_at", DateTime(timezone=True), nullable=False),
        PrimaryKeyConstraint("tenant_id", "principal_id", "method", "route", "key"),
    )


def advisory_lock_id(name: str) -> int:
    """Signed 64-bit lock id derived from the scope (pg advisory locks take bigint)."""
    digest = hashlib.sha256(name.encode("utf-8")).digest()
    return int(struct.unpack(">q", digest[:8])[0])


class PostgresIdempotencyStore:
    """:class:`~papita.core.idempotency.IdempotencyStore` backed by the caller's session.

    The caller commits: ``complete`` only inserts, so the response row and the domain
    write share one transaction (no "done but not recorded" window).
    """

    def __init__(self, session: Session, table: Table, *, ttl: timedelta = timedelta(hours=24)) -> None:
        self.session = session
        self.table = table
        self.ttl = ttl

    def _where(self, scope: IdempotencyScope) -> list[ColumnElement[bool]]:
        t = self.table.c
        return [
            t.tenant_id == scope.tenant_id,
            t.principal_id == scope.principal_id,
            t.method == scope.method,
            t.route == scope.route,
            t.key == scope.key,
        ]

    def begin(self, scope: IdempotencyScope, req_hash: str) -> StoredResponse | None:
        """Lock the scope, then replay a live stored response or raise on payload mismatch.

        Raises:
            IdempotencyInProgressError: another transaction holds the scope's lock.
            IdempotencyKeyReusedError: the key was stored with a different request hash.
        """
        locked = self.session.execute(
            text("SELECT pg_try_advisory_xact_lock(:id)"), {"id": advisory_lock_id(scope.lock_name())}
        ).scalar()
        if not locked:
            raise IdempotencyInProgressError()
        row = self.session.execute(select(self.table).where(*self._where(scope))).mappings().first()
        if row is None:
            return None
        expires_at: datetime = row["expires_at"]
        if expires_at <= utcnow():
            self.session.execute(delete(self.table).where(*self._where(scope)))
            return None
        if row["request_hash"] != req_hash:
            raise IdempotencyKeyReusedError()
        return StoredResponse(
            status_code=row["status_code"],
            body=row["response_body"],
            headers=dict(row["response_headers"] or {}),
        )

    def complete(self, scope: IdempotencyScope, req_hash: str, response: StoredResponse) -> None:
        """Insert the response row (in the caller's transaction)."""
        self.session.execute(
            insert(self.table).values(
                tenant_id=scope.tenant_id,
                principal_id=scope.principal_id,
                method=scope.method,
                route=scope.route,
                key=scope.key,
                request_hash=req_hash,
                status_code=response.status_code,
                response_body=response.body,
                response_headers=dict(response.headers),
                expires_at=utcnow() + self.ttl,
            )
        )


def purge_expired(session: Session, table: Table, *, batch: int = 1000) -> int:
    """Delete up to ``batch`` expired rows; returns how many were removed."""
    pk = list(table.primary_key.columns)
    subquery = select(*pk).where(table.c.expires_at <= utcnow()).limit(batch)
    result = session.execute(delete(table).where(tuple_(*pk).in_(subquery)))
    return int(getattr(result, "rowcount", 0) or 0)
