from __future__ import annotations

import pytest

from papita.data.engine import build_engine
from papita.data.migrations import (
    append_only_sql,
    create_app_role_sql,
    enable_tenant_rls_sql,
    grant_sql,
)
from papita.data.tenancy import TenancyConfig


@pytest.mark.parametrize("bad", ["Robert'); DROP TABLE x;--", "UPPER", "1abc", "a b", ""])
def test_identifiers_rejected(bad: str) -> None:
    with pytest.raises(ValueError, match="invalid"):
        enable_tenant_rls_sql(bad)
    with pytest.raises(ValueError, match="invalid"):
        create_app_role_sql(bad)


def test_rls_sql_shape() -> None:
    sql = enable_tenant_rls_sql("public.items")
    assert sql[1] == "ALTER TABLE public.items FORCE ROW LEVEL SECURITY"
    assert "WITH CHECK" in sql[3]
    assert "TO papita_app" in sql[3]


def test_grant_rejects_unknown_privilege() -> None:
    with pytest.raises(ValueError, match="privileges"):
        grant_sql("items", "papita_app", ["ALL; DROP"])


def test_append_only_revokes() -> None:
    assert append_only_sql("ledger")[-1] == "REVOKE UPDATE, DELETE, TRUNCATE ON ledger FROM papita_app"


def test_tenancy_config_validates() -> None:
    with pytest.raises(ValueError, match="identifier"):
        TenancyConfig(app_role="x; RESET ROLE")
    with pytest.raises(ValueError, match="setting_name"):
        TenancyConfig(setting_name="tenant")


def test_engine_guards() -> None:
    with pytest.raises(ValueError, match="empty"):
        build_engine("")
    with pytest.raises(ValueError, match="row-level security"):
        build_engine("sqlite://")
    assert not build_engine("sqlite://", allow_sqlite=True, echo=True).echo
