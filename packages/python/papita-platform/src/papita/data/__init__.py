"""SQLAlchemy integration (extra ``sqlalchemy``; ``postgres`` for the driver)."""

from papita.core._optional import require

require("sqlalchemy", extra="sqlalchemy")

from papita.data.base import (  # noqa: E402
    AuditMixin,
    Base,
    SoftDeleteMixin,
    TenantOwnedMixin,
    TimestampMixin,
    composite_fk,
)
from papita.data.engine import build_engine  # noqa: E402
from papita.data.tenancy import TenancyConfig, TenancyMode, TenantSessionFactory  # noqa: E402
from papita.data.uow import UnitOfWork  # noqa: E402

__all__ = [
    "AuditMixin",
    "Base",
    "SoftDeleteMixin",
    "TenancyConfig",
    "TenancyMode",
    "TenantOwnedMixin",
    "TenantSessionFactory",
    "TimestampMixin",
    "UnitOfWork",
    "build_engine",
    "composite_fk",
]
