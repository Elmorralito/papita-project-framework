"""Declarative base, naming convention and common mixins."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import DateTime, ForeignKeyConstraint, MetaData, String, Uuid, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def utcnow() -> datetime:
    """Timezone-aware UTC now (never naive)."""
    return datetime.now(UTC)


class Base(DeclarativeBase):
    """Declarative base with deterministic constraint names (stable Alembic diffs)."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class TimestampMixin:
    """``created_at`` / ``updated_at`` maintained by the database clock."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class AuditMixin:
    """Who created / last changed the row (principal ids, never emails)."""

    created_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(128), nullable=True)


class SoftDeleteMixin:
    """Soft delete marker; queries must filter ``deleted_at IS NULL`` explicitly."""

    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    @property
    def is_deleted(self) -> bool:
        """True once soft-deleted."""
        return self.deleted_at is not None


class TenantOwnedMixin:
    """Composite primary key ``(tenant_id, id)`` so cross-tenant FKs are impossible.

    Child tables reference parents with :func:`composite_fk`, which includes
    ``tenant_id`` — a row can only point at a parent in its own tenant.
    """

    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


def composite_fk(
    columns: tuple[str, str],
    parent_table: str,
    *,
    parent_columns: tuple[str, str] = ("tenant_id", "id"),
    ondelete: str | None = "RESTRICT",
    name: str | None = None,
) -> ForeignKeyConstraint:
    """``FOREIGN KEY (tenant_id, <fk>) REFERENCES parent (tenant_id, id)``."""
    return ForeignKeyConstraint(
        list(columns),
        [f"{parent_table}.{col}" for col in parent_columns],
        ondelete=ondelete,
        name=name,
    )
