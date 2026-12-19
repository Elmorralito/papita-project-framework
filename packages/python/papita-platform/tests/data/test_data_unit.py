from __future__ import annotations

import re
from unittest.mock import MagicMock

import pytest
from sqlalchemy import MetaData

from papita.core.errors import BadRequestError, UnauthorizedError
from papita.core.idempotency import IdempotencyInProgressError, IdempotencyScope
from papita.data.engine import build_engine
from papita.data.idempotency import PostgresIdempotencyStore, idempotency_table
from papita.data.migrations import (
    append_only_sql,
    create_app_role_sql,
    enable_tenant_rls_sql,
    grant_sql,
)
from papita.data.tenancy import SINGLE_OWNER_TENANT, TenancyConfig, TenancyMode, TenantSessionFactory

IDEM_KEY = "-".join(["idem", "test", "0001"])


@pytest.mark.parametrize("bad", ["Robert'); DROP TABLE x;--", "UPPER", "1abc", "a b", ""])
def test_identifiers_rejected(bad: str) -> None:
    with pytest.raises(ValueError, match="invalid"):
        enable_tenant_rls_sql(bad)
    with pytest.raises(ValueError, match="invalid"):
        create_app_role_sql(bad)


def test_rls_sql_shape() -> None:
    sql = enable_tenant_rls_sql("public.items")
    assert sql[1] == "ALTER TABLE public.items FORCE ROW LEVEL SECURITY"
    assert "WITH CHECK" in sql[-1]
    assert "TO papita_app" in sql[-1]


def test_rls_sql_shared_null_select_and_partitions() -> None:
    sql = enable_tenant_rls_sql(
        "papita_transactions.categories",
        column="owner_id",
        allow_shared_null_select=True,
        include_partitions=True,
    )
    joined = "\n".join(sql)
    assert "FOR SELECT TO papita_app USING (owner_id IS NULL OR owner_id = NULLIF" in joined
    assert "FOR INSERT TO papita_app WITH CHECK (owner_id = NULLIF" in joined
    assert "FOR UPDATE TO papita_app USING (owner_id = NULLIF" in joined
    assert "FOR DELETE TO papita_app USING (owner_id = NULLIF" in joined
    assert "WITH RECURSIVE children(oid)" in joined
    assert "FROM pg_inherits" in joined
    assert "to_regclass('papita_transactions.categories')" in joined
    # Verify format('...') template strings do not contain unescaped inner single quotes.
    block = sql[-1]
    assert "current_setting(%L, true), %L" in block
    assert "current_setting('app.tenant_id'" not in block
    assert "', '')::uuid" not in block


def test_app_role_refuses_existing_role_that_bypasses_rls() -> None:
    sql = create_app_role_sql("papita_app")
    assert "CREATE ROLE papita_app NOLOGIN NOBYPASSRLS" in sql
    assert "rolbypassrls OR rolsuper" in sql
    assert "RAISE EXCEPTION" in sql


def test_grant_rejects_unknown_privilege() -> None:
    with pytest.raises(ValueError, match="privileges"):
        grant_sql("items", "papita_app", ["ALL; DROP"])


def test_append_only_revokes() -> None:
    assert append_only_sql("ledger")[-1] == "REVOKE UPDATE, DELETE, TRUNCATE ON ledger FROM papita_app"


def _trigger_names(statements: list[str], verb: str) -> list[str]:
    return [m[1] for s in statements if (m := re.match(rf"{verb} (\S+)", s))]


def test_append_only_trigger_names_are_distinct_postgres_identifiers() -> None:
    short = append_only_sql("ledger")
    assert _trigger_names(short, "CREATE TRIGGER") == ["ledger_append_only", "ledger_no_truncate"]
    statements = append_only_sql("s" * 40 + "." + "t" * 40)
    created = _trigger_names(statements, "CREATE TRIGGER")
    assert _trigger_names(statements, "DROP TRIGGER IF EXISTS") == created
    assert len(created) == 2
    assert all(len(name) <= 63 for name in created)
    assert len({name[:63] for name in created}) == 2


def test_tenancy_config_validates() -> None:
    with pytest.raises(ValueError, match="identifier"):
        TenancyConfig(app_role="x; RESET ROLE")
    with pytest.raises(ValueError, match="setting_name"):
        TenancyConfig(setting_name="tenant")
    with pytest.raises(ValueError, match="mode must be one of"):
        TenancyConfig(mode="single-owner")  # type: ignore[arg-type]


def test_tenancy_mode_string_is_coerced() -> None:
    config = TenancyConfig(mode="single_owner")  # type: ignore[arg-type]
    assert config.mode is TenancyMode.SINGLE_OWNER
    factory = TenantSessionFactory(MagicMock(), config)
    assert factory.resolve_tenant(None) == SINGLE_OWNER_TENANT


def test_resolve_tenant_raises_envelope_errors() -> None:
    factory = TenantSessionFactory(MagicMock())
    with pytest.raises(UnauthorizedError) as missing:
        factory.resolve_tenant(None)
    assert isinstance(missing.value, PermissionError)
    with pytest.raises(BadRequestError) as malformed:
        factory.resolve_tenant("not-a-uuid")
    assert isinstance(malformed.value, ValueError)


def test_engine_guards() -> None:
    with pytest.raises(ValueError, match="empty"):
        build_engine("")
    with pytest.raises(ValueError, match="row-level security"):
        build_engine("sqlite://")
    assert not build_engine("sqlite://", allow_sqlite=True, echo=True).echo


@pytest.mark.parametrize("url", ["mysql://app@db/x", "mssql+pyodbc://app@db/x", "oracle://app@db/x"])
def test_engine_refuses_backends_without_rls(url: str) -> None:
    with pytest.raises(ValueError, match="PostgreSQL"):
        build_engine(url)
    with pytest.raises(ValueError, match="PostgreSQL"):
        build_engine(url, allow_sqlite=True)


def test_idempotency_in_progress_when_lock_is_held() -> None:
    session = MagicMock()
    session.execute.return_value.scalar.return_value = False
    store = PostgresIdempotencyStore(session, idempotency_table(MetaData()))
    with pytest.raises(IdempotencyInProgressError):
        store.begin(IdempotencyScope("t", "p", "POST", "/x", IDEM_KEY), "h")
    assert "pg_try_advisory_xact_lock" in str(session.execute.call_args_list[0].args[0])
    assert session.execute.call_count == 1
