"""Tenant-scoped sessions on PostgreSQL row-level security (ADR-0004).

Every transaction on a tenant session runs::

    SET LOCAL ROLE <app_role>;                         -- NOBYPASSRLS
    SELECT set_config('<setting>', '<tenant>', true);  -- transaction-local

so the policy ``tenant_id = current_setting(...)`` applies even if the connecting user
owns the tables. Both are transaction-local: nothing leaks to the next pooled checkout.
"""

from __future__ import annotations

import enum
import logging
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, event, text
from sqlalchemy.orm import Session, sessionmaker

from papita.core import context
from papita.core.errors import BadRequestError, UnauthorizedError

logger = logging.getLogger("papita.data.tenancy")

_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_SETTING = re.compile(r"^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$")

SINGLE_OWNER_TENANT = uuid.UUID("00000000-0000-0000-0000-000000000001")


class TenancyMode(enum.StrEnum):
    """``multi``: tenant per request. ``single_owner``: one fixed tenant, same RLS path."""

    MULTI = "multi"
    SINGLE_OWNER = "single_owner"


class TenantRequiredError(UnauthorizedError, PermissionError):
    """No tenant is bound to the request (still a ``PermissionError`` for older callers)."""

    default_message = "A tenant is required for this request."


class InvalidTenantError(BadRequestError, ValueError):
    """The tenant id is malformed (still a ``ValueError`` for older callers)."""

    default_message = "The tenant id is invalid."


def _identifier(value: str, *, what: str) -> str:
    if not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"{what} must be a lowercase SQL identifier")
    return value


@dataclass(frozen=True, slots=True)
class TenancyConfig:
    """RLS wiring. Identifiers are validated because they are interpolated into SQL."""

    mode: TenancyMode = TenancyMode.MULTI
    app_role: str = "papita_app"
    setting_name: str = "app.tenant_id"
    single_owner_tenant: uuid.UUID = SINGLE_OWNER_TENANT
    unscoped_role: str | None = None

    def __post_init__(self) -> None:
        try:
            mode = TenancyMode(self.mode)
        except ValueError:
            allowed = ", ".join(m.value for m in TenancyMode)
            raise ValueError(f"mode must be one of: {allowed}") from None
        object.__setattr__(self, "mode", mode)
        _identifier(self.app_role, what="app_role")
        if self.unscoped_role is not None:
            _identifier(self.unscoped_role, what="unscoped_role")
        if not _SETTING.fullmatch(self.setting_name):
            raise ValueError("setting_name must look like 'namespace.name'")


def bind_tenant(connection: Connection, tenant_id: uuid.UUID, config: TenancyConfig) -> None:
    """Apply role + tenant setting to the connection's current transaction."""
    connection.execute(text(f"SET LOCAL ROLE {config.app_role}"))
    connection.execute(
        text("SELECT set_config(:name, :value, true)"),
        {"name": config.setting_name, "value": str(tenant_id)},
    )


class TenantSessionFactory:
    """Creates sessions that are pinned to one tenant for every transaction they open."""

    def __init__(self, session_factory: sessionmaker[Session], config: TenancyConfig | None = None) -> None:
        self._factory = session_factory
        self.config = config or TenancyConfig()

    def resolve_tenant(self, tenant_id: uuid.UUID | str | None) -> uuid.UUID:
        """Validate the tenant id; single-owner mode always yields the fixed tenant.

        Raises:
            TenantRequiredError: no tenant is bound (renders as 401).
            InvalidTenantError: the tenant id is not a UUID (renders as 400).
        """
        if self.config.mode == TenancyMode.SINGLE_OWNER:
            return self.config.single_owner_tenant
        if tenant_id is None:
            raise TenantRequiredError("no tenant bound to this request")
        if isinstance(tenant_id, uuid.UUID):
            return tenant_id
        try:
            return uuid.UUID(str(tenant_id))
        except ValueError as exc:
            raise InvalidTenantError() from exc

    @contextmanager
    def tenant_session(self, tenant_id: uuid.UUID | str | None = None) -> Iterator[Session]:
        """Session whose every transaction is scoped to ``tenant_id`` (or the context's)."""
        resolved = self.resolve_tenant(tenant_id if tenant_id is not None else context.tenant_id_var.get())
        session = self._factory()
        config = self.config

        @event.listens_for(session, "after_begin")
        def _scope(_sess: Session, _tx: Any, conn: Connection) -> None:
            bind_tenant(conn, resolved, config)

        token = context.tenant_id_var.set(str(resolved))
        try:
            yield session
        finally:
            context.tenant_id_var.reset(token)
            session.close()

    @contextmanager
    def unscoped_session(self, *, reason: str) -> Iterator[Session]:
        """Session without tenant scoping (migrations, cross-tenant jobs). Always logged."""
        if not reason.strip():
            raise ValueError("unscoped sessions require a reason")
        logger.warning("unscoped database session opened", extra={"reason": reason})
        session = self._factory()
        role = self.config.unscoped_role
        if role is not None:

            @event.listens_for(session, "after_begin")
            def _role(_sess: Session, _tx: Any, conn: Connection) -> None:
                conn.execute(text(f"SET LOCAL ROLE {role}"))

        try:
            yield session
        finally:
            session.close()
