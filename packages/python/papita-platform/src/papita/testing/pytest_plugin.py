"""pytest plugin (auto-loaded via the ``pytest11`` entry point).

Fixtures are lazy: nothing here imports optional extras or starts containers unless a
test asks for the fixture.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from papita.core.settings import PlatformSettings

TEST_DATABASE_ENV = "PAPITA_TEST_DATABASE_URL"
POSTGRES_IMAGE_ENV = "PAPITA_TEST_POSTGRES_IMAGE"
DEFAULT_POSTGRES_IMAGE = "postgres:17-alpine"


def pytest_configure(config: pytest.Config) -> None:
    """Register platform markers."""
    config.addinivalue_line("markers", "postgres: needs a PostgreSQL database (testcontainers or env URL)")


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    """SQLAlchemy URL for a throwaway PostgreSQL.

    Uses ``PAPITA_TEST_DATABASE_URL`` when set (CI service container), otherwise starts a
    testcontainers PostgreSQL. Skips when neither is available.
    """
    url = os.environ.get(TEST_DATABASE_ENV)
    if url:
        yield url
        return
    try:
        from testcontainers.postgres import PostgresContainer  # noqa: PLC0415
    except ImportError:
        pytest.skip("testcontainers is not installed and PAPITA_TEST_DATABASE_URL is unset")
    image = os.environ.get(POSTGRES_IMAGE_ENV, DEFAULT_POSTGRES_IMAGE)
    try:
        container = PostgresContainer(image, driver="psycopg")
        container.start()
    except Exception as exc:  # noqa: BLE001 - docker missing/unreachable
        pytest.skip(f"cannot start PostgreSQL container: {type(exc).__name__}")
    try:
        yield container.get_connection_url()
    finally:
        container.stop()


@pytest.fixture
def platform_settings() -> Callable[..., PlatformSettings]:
    """Factory building ``PlatformSettings`` for the CI environment with overrides."""

    def factory(**overrides: Any) -> PlatformSettings:
        values: dict[str, Any] = {"environment": "ci", "service_name": "test-service"}
        values.update(overrides)
        return PlatformSettings(**values)

    return factory
