"""FastAPI integration (extra ``fastapi``)."""

from papita.core._optional import require

require("fastapi", extra="fastapi")

from papita.web.app import create_app  # noqa: E402
from papita.web.client_ip import TrustedProxies  # noqa: E402
from papita.web.dependencies import (  # noqa: E402
    NETWORK_ZONES,
    AccessZone,
    ClientIp,
    IdempotencyKey,
    NetworkZone,
    access_zone,
    client_ip,
    idempotency_key,
    require_zones,
)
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
    "NETWORK_ZONES",
    "AccessZone",
    "BodySizeLimitMiddleware",
    "ClientIp",
    "CookieCsrfMiddleware",
    "CorrelationMiddleware",
    "CsrfConfig",
    "HealthRegistry",
    "IdempotencyKey",
    "NetworkZone",
    "SecurityHeadersConfig",
    "SecurityHeadersMiddleware",
    "TrustedProxies",
    "access_zone",
    "client_ip",
    "create_app",
    "health_router",
    "idempotency_key",
    "install_error_handlers",
    "require_zones",
]
