from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import APIRouter, Depends, FastAPI

from papita.core.settings import PlatformSettings
from papita.data.uow import UnitOfWork
from papita.testing import assert_layer_imports, assert_no_imports
from papita.testing.rls import (
    assert_rls_coverage,
    coverage_problems,
    expression_reads_column,
    unscoped_policies,
)
from papita.testing.routes import assert_unsafe_routes_use_dependency
from papita.web import IdempotencyKey, idempotency_key


def _write(root: Path, rel: str, body: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)


def _scaffold_outer_layers(root: Path) -> None:
    for layer in ("infrastructure", "presentation"):
        _write(root, f"{layer}/__init__.py", "")


def test_layering_violations(tmp_path: Path) -> None:
    _scaffold_outer_layers(tmp_path)
    _write(tmp_path, "domain/__init__.py", "")
    _write(tmp_path, "domain/model.py", "from dataclasses import dataclass\n")
    _write(tmp_path, "application/service.py", "from app.domain.model import x\n")
    assert_layer_imports(tmp_path, "app")

    _write(tmp_path, "domain/bad.py", "import sqlalchemy\nfrom ..infrastructure import repo\n")
    _write(tmp_path, "application/bad.py", "from app.presentation.api import router\n")
    with pytest.raises(AssertionError) as info:
        assert_layer_imports(tmp_path, "app")
    message = str(info.value)
    assert "domain/bad.py:1 imports sqlalchemy" in message
    assert "domain/bad.py:2 imports app.infrastructure" in message
    assert "application/bad.py:1 imports app.presentation.api" in message


def test_layering_flags_submodules_imported_by_name(tmp_path: Path) -> None:
    _scaffold_outer_layers(tmp_path)
    _write(tmp_path, "application/__init__.py", "")
    _write(tmp_path, "domain/model.py", "from .. import infrastructure\nfrom app import presentation\n")
    _write(tmp_path, "domain/ok.py", "from fastapi import Depends\n")
    with pytest.raises(AssertionError) as info:
        assert_layer_imports(tmp_path, "app")
    lines = str(info.value).splitlines()[1:]
    assert any("domain/model.py:1 imports app.infrastructure" in line for line in lines)
    assert any("domain/model.py:2 imports app.presentation" in line for line in lines)
    assert sum("domain/ok.py:1 imports fastapi" in line for line in lines) == 1
    assert len(lines) == 3


def test_layering_fails_when_nothing_is_scanned(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match="no Python files"):
        assert_layer_imports(tmp_path / "missing", "app")
    with pytest.raises(AssertionError, match="no Python files"):
        assert_no_imports(tmp_path, "pkg", {"core": ["requests"]})


def test_layering_lists_every_empty_layer(tmp_path: Path) -> None:
    _write(tmp_path, "domain/model.py", "")
    _write(tmp_path, "application/service.py", "")
    with pytest.raises(AssertionError) as info:
        assert_layer_imports(tmp_path, "app")
    assert str(info.value).endswith("for layers infrastructure, presentation")
    _write(tmp_path, "core/x.py", "")
    with pytest.raises(AssertionError, match=r"for layers adapters$"):
        assert_no_imports(tmp_path, "pkg", {"core": ["requests"], "adapters": []})


def _var(attno: int, levelsup: int = 0, varno: int = 1) -> str:
    return (
        f"{{VAR :varno {varno} :varattno {attno} :vartype 2950 :vartypmod -1 :varcollid 0 "
        f":varnullingrels (b) :varlevelsup {levelsup} :varnosyn {varno} :varattnosyn {attno} :location 32}}"
    )


def _sublink(quals: str) -> str:
    return (
        "{SUBLINK :subLinkType 0 :subLinkId 0 :testexpr <> :operName <> :subselect {QUERY :commandType 1 "
        ':rtable ({RANGETBLENTRY :eref {ALIAS :aliasname a :colnames ("tenant_id" "uname")} :rtekind 0}) '
        f":jointree {{FROMEXPR :fromlist ({{RANGETBLREF :rtindex 1}}) :quals {quals}}} :targetList <>}} :location 32}}"
    )


TENANT_EQ = "{OPEXPR :opno 2972 :args (" + _var(1) + " {FUNCEXPR :funcid 2077 :args <>}) :location 42}"
OPEN_TRUE = "{CONST :consttype 16 :constlen 1 :constbyval true :constisnull false :constvalue 1 [ 1 0 0 0 ]}"


@pytest.mark.parametrize(
    ("node_tree", "expected"),
    [
        (TENANT_EQ, True),
        (OPEN_TRUE, False),
        ("{OPEXPR :args (" + _var(2) + " {CONST :consttype 25}) :location 4}", False),
        ("{OPEXPR :args (" + _var(1, varno=2) + ") :location 4}", False),
        (_sublink("{NULLTEST :arg " + _var(1) + " :nulltesttype 1}"), False),
        (_sublink("{OPEXPR :args (" + _var(1) + " " + _var(1, levelsup=1) + ")}"), True),
        (_sublink(_sublink("{OPEXPR :args (" + _var(1, levelsup=1) + ")}")), False),
        (_sublink(_sublink("{OPEXPR :args (" + _var(1, levelsup=2) + ")}")), True),
        ("{BOOLEXPR :boolop or :args (" + TENANT_EQ + " " + _sublink(_var(1)) + ")}", True),
        ('{ALIAS :colnames ("x\\{QUERY\\ \\}")} ' + _var(1), True),
        ("}" + _var(1), False),
        ("{VAR :varno 1 :varattno 1 :varnosyn 1 :location 3}", False),
    ],
)
def test_expression_reads_column(node_tree: str, expected: bool) -> None:
    assert expression_reads_column(node_tree, 1) is expected


def test_unscoped_policies_checks_using_and_with_check() -> None:
    policies = [
        ["scoped", TENANT_EQ, TENANT_EQ],
        ["insert_only", None, TENANT_EQ],
        ["open_check", TENANT_EQ, OPEN_TRUE],
        ["admin_bypass", _sublink(_var(1)), None],
    ]
    assert unscoped_policies(policies, 1) == ["open_check", "admin_bypass"]
    assert unscoped_policies(None, 1) == []


def test_rls_coverage_fails_when_no_table_matches() -> None:
    connection = MagicMock()
    connection.execute.return_value.all.return_value = []
    with pytest.raises(AssertionError, match="no tables"):
        assert_rls_coverage(connection, schema="app")
    connection.execute.return_value.all.return_value = [("docs", True, True, True, [], 1)]
    with pytest.raises(AssertionError, match="no tables"):
        assert_rls_coverage(connection, schema="app", exempt=["docs"])


def test_rls_coverage_checks_policy_role_and_column() -> None:
    connection = MagicMock()
    connection.execute.return_value.all.return_value = [
        ("docs", True, True, False, [], 1),
        ("notes", True, True, True, [["scoped", TENANT_EQ, None]], 1),
    ]
    with pytest.raises(AssertionError) as info:
        assert_rls_coverage(connection, app_role="svc_role")
    assert str(info.value).splitlines()[1:] == ["public.docs: missing policy"]
    query, params = connection.execute.call_args.args
    assert params == {"schema": "public", "column": "tenant_id", "role": "svc_role"}
    for fragment in ("pg_depend", "polroles", "polpermissive", "pg_has_role"):
        assert fragment in str(query)


def test_rls_coverage_fails_on_unscoped_permissive_policy() -> None:
    connection = MagicMock()
    connection.execute.return_value.all.return_value = [
        ("docs", True, True, True, [["open_all", OPEN_TRUE, None], ["scoped", TENANT_EQ, None]], 1)
    ]
    with pytest.raises(AssertionError) as info:
        assert_rls_coverage(connection, schema="app")
    assert str(info.value).splitlines()[1:] == [
        "app.docs: permissive policy open_all does not filter on tenant_id"
    ]


def test_rls_coverage_problems_combine_and_sort() -> None:
    rows = [
        ("b", True, True, True, None),
        ("z", False, True, True, ["p2", "p1"]),
        ("a", True, True, True, []),
    ]
    assert coverage_problems(rows, schema="s", tenant_column="org_id") == [
        "s.z: missing ENABLE; permissive policy p2 does not filter on org_id; "
        "permissive policy p1 does not filter on org_id"
    ]


def test_assert_no_imports_custom(tmp_path: Path) -> None:
    _write(tmp_path, "core/x.py", "import requests\n")
    with pytest.raises(AssertionError, match="requests"):
        assert_no_imports(tmp_path, "pkg", {"core": ["requests"]})


def test_unsafe_routes_policy() -> None:
    router = APIRouter()

    @router.post("/items")
    def create(key: IdempotencyKey) -> None: ...

    @router.delete("/items/{item_id}")
    def remove(item_id: str) -> None: ...

    @router.post("/login")
    def login() -> None: ...

    @router.get("/items")
    def list_items() -> None: ...

    guarded = APIRouter()

    @guarded.put("/settings")
    def put_settings() -> None: ...

    outer = APIRouter()
    outer.include_router(router, prefix="/v1")
    app = FastAPI()
    app.include_router(outer, prefix="/api")
    app.include_router(guarded, prefix="/api", dependencies=[Depends(idempotency_key)])
    with pytest.raises(AssertionError) as info:
        assert_unsafe_routes_use_dependency(app, idempotency_key, allow=["/api/v1/login"])
    assert str(info.value).splitlines()[1:] == ["DELETE /api/v1/items/{item_id}"]
    assert_unsafe_routes_use_dependency(
        app, idempotency_key, allow=["/api/v1/login", "/api/v1/items/{item_id}"]
    )


def test_unsafe_routes_policy_rejects_empty_app() -> None:
    with pytest.raises(AssertionError, match="no API routes"):
        assert_unsafe_routes_use_dependency(FastAPI(), idempotency_key)


def test_platform_settings_fixture(platform_settings: object) -> None:
    settings = platform_settings(log_level="DEBUG")  # type: ignore[operator]
    assert isinstance(settings, PlatformSettings)
    assert settings.environment == "ci"


@pytest.mark.parametrize(("mode", "commit", "flush"), [("commit", 1, 0), ("flush", 0, 1)])
def test_unit_of_work(mode: str, commit: int, flush: int) -> None:
    session = MagicMock()
    with UnitOfWork(session, mode=mode):  # type: ignore[arg-type]
        pass
    assert session.commit.call_count == commit
    assert session.flush.call_count == flush
    session = MagicMock()
    with pytest.raises(RuntimeError), UnitOfWork(session):
        raise RuntimeError
    session.rollback.assert_called_once()
    session.commit.assert_not_called()
