"""FastAPI integration (extra ``fastapi``)."""

from papita.core._optional import require

require("fastapi", extra="fastapi")

from papita.web.app import create_app  # noqa: E402
from papita.web.client_ip import TrustedProxies  # noqa: E402
from papita.web.dependencies import ClientIp, IdempotencyKey, client_ip, idempotency_key  # noqa: E402
from papita.web.errors import install_error_handlers  # noqa: E402
from papita.web.health import HealthRegistry, health_router  # noqa: E402
from papita.web.middleware import (  # noqa: E402
    BodySizeLimitMiddleware,
    CookieCsrfMiddleware,
    CorrelationMiddleware,
    CsrfConfig,
    SecurityHeadersConfig,
    SecurityHeadersMiddleware,
)

__all__ = [
    "BodySizeLimitMiddleware",
    "ClientIp",
    "CookieCsrfMiddleware",
    "CorrelationMiddleware",
    "CsrfConfig",
    "HealthRegistry",
    "IdempotencyKey",
    "SecurityHeadersConfig",
    "SecurityHeadersMiddleware",
    "TrustedProxies",
    "client_ip",
    "create_app",
    "health_router",
    "idempotency_key",
    "install_error_handlers",
]
