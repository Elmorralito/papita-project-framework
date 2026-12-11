from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import APIRouter, Depends, FastAPI

from papita.core.settings import PlatformSettings
from papita.data.uow import UnitOfWork
from papita.testing import assert_layer_imports, assert_no_imports
from papita.testing.routes import assert_unsafe_routes_use_dependency
from papita.web import IdempotencyKey, idempotency_key


def _write(root: Path, rel: str, body: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)


def test_layering_violations(tmp_path: Path) -> None:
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
