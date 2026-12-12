from __future__ import annotations

import secrets

import pytest

from minimal_app.settings import AppSettings


@pytest.fixture
def settings() -> AppSettings:
    """Settings for tests: no real services, a fresh random secret per test."""
    return AppSettings(
        environment="ci",
        log_json=False,
        session_secret=secrets.token_urlsafe(48),
    )
