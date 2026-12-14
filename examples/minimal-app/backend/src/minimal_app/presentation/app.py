"""App factory: wires settings, error mapping, readiness checks and routers."""

from __future__ import annotations

from fastapi import FastAPI
from papita.core import ErrorRegistry
from papita.core.logging import configure_logging
from papita.web import HealthRegistry, create_app

from minimal_app import __version__
from minimal_app.domain.errors import DomainError
from minimal_app.infrastructure import health as checks
from minimal_app.presentation.routers import router
from minimal_app.settings import AppSettings, get_settings


def build_app(settings: AppSettings | None = None) -> FastAPI:
    """Build the ASGI app; tests pass their own settings."""
    settings = settings or get_settings()
    configure_logging(
        service=settings.service_name,
        environment=settings.environment.value,
        level=settings.log_level,
        json_output=settings.log_json,
    )

    errors = ErrorRegistry()
    errors.register(DomainError, http_status=422, code="DOMAIN_RULE_VIOLATED")

    health = HealthRegistry()
    health.add("self", checks.always_ready())

    return create_app(
        settings,
        routers=[router],
        health=health,
        error_registry=errors,
        version=__version__,
    )
