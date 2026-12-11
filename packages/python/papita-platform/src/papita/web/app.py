"""FastAPI application factory with the platform middleware stack."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, Literal

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import Receive, Scope, Send

from papita.core.errors import ErrorRegistry
from papita.core.settings import Environment, PlatformSettings
from papita.web.client_ip import TrustedProxies
from papita.web.errors import install_error_handlers
from papita.web.health import HealthRegistry, health_router
from papita.web.middleware import (
    BodySizeLimitMiddleware,
    CookieCsrfMiddleware,
    CorrelationMiddleware,
    CsrfConfig,
    MetricsMiddleware,
    SecurityHeadersConfig,
    SecurityHeadersMiddleware,
)

logger = logging.getLogger("papita.web")

MetricsMode = Literal["port", "route", "off"]
Lifespan = Callable[[FastAPI], AbstractAsyncContextManager[Any]]

HEALTH_PREFIX = "/health"


class _ProbeAwareTrustedHostMiddleware(TrustedHostMiddleware):
    """Host checking that lets health probes through: kubelet sends the pod IP as ``Host``."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "") if scope["type"] == "http" else ""
        if path == HEALTH_PREFIX or path.startswith(f"{HEALTH_PREFIX}/"):
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


def create_app(
    settings: PlatformSettings,
    *,
    routers: Sequence[APIRouter] = (),
    api_prefix: str = "/api",
    health: HealthRegistry | None = None,
    error_registry: ErrorRegistry | None = None,
    csrf: CsrfConfig | None = None,
    lifespan: Lifespan | None = None,
    metrics: MetricsMode = "port",
    metrics_port: int = 9100,
    title: str | None = None,
    version: str = "0.1.0",
) -> FastAPI:
    """Build a FastAPI app with the platform defaults.

    Middleware, outermost first: correlation → body limit → security headers →
    trusted host → CORS → cookie CSRF → metrics. Error handlers render the envelope.
    """
    request_metrics: Any = None
    if metrics != "off":
        from papita.web.metrics import RequestMetrics  # noqa: PLC0415 - optional extra

        request_metrics = RequestMetrics()

    @asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[Any]:
        if metrics == "port":
            request_metrics.start_server(metrics_port)
            logger.info("metrics server listening", extra={"port": metrics_port})
        if lifespan is None:
            yield None
        else:
            async with lifespan(app) as state:
                yield state

    docs = settings.docs_enabled
    app = FastAPI(
        title=title or settings.service_name,
        version=version,
        lifespan=_lifespan,
        docs_url=f"{api_prefix}/docs" if docs else None,
        redoc_url=None,
        openapi_url=f"{api_prefix}/openapi.json" if docs else None,
    )
    app.state.settings = settings
    app.state.trusted_proxies = TrustedProxies(settings.trusted_proxies)

    install_error_handlers(app, error_registry)
    app.include_router(health_router(health or HealthRegistry()))
    for router in routers:
        app.include_router(router, prefix=api_prefix)

    if request_metrics is not None:
        app.state.metrics = request_metrics
        app.add_middleware(MetricsMiddleware, metrics=request_metrics, skip_paths=("/health", "/metrics"))
        if metrics == "route":

            @app.get("/metrics", include_in_schema=False)
            async def metrics_endpoint() -> Response:
                payload, content_type = request_metrics.render()
                return Response(payload, media_type=content_type)

    if csrf is not None:
        app.add_middleware(CookieCsrfMiddleware, config=csrf)
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["Content-Type", "Idempotency-Key", "X-Correlation-ID", "X-Requested-With"],
            expose_headers=["X-Correlation-ID", "Retry-After"],
        )
    if settings.environment not in (Environment.LOCAL, Environment.CI):
        app.add_middleware(_ProbeAwareTrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    app.add_middleware(
        SecurityHeadersMiddleware,
        config=SecurityHeadersConfig(hsts=settings.environment.is_hardened, api_prefix=api_prefix),
    )
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_body_bytes)
    app.add_middleware(CorrelationMiddleware)
    return app
