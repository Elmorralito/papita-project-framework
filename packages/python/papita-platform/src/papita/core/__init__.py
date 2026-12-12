"""Core primitives with no optional dependencies (pydantic only)."""

from papita.core.errors import (
    BadRequestError,
    ConflictError,
    ErrorRegistry,
    ForbiddenError,
    NotFoundError,
    PlatformError,
    RateLimitedError,
    ServiceUnavailableError,
    UnauthorizedError,
    ValidationFailedError,
    error_body,
)
from papita.core.settings import Environment, PlatformSettings

__all__ = [
    "BadRequestError",
    "ConflictError",
    "Environment",
    "ErrorRegistry",
    "ForbiddenError",
    "NotFoundError",
    "PlatformError",
    "PlatformSettings",
    "RateLimitedError",
    "ServiceUnavailableError",
    "UnauthorizedError",
    "ValidationFailedError",
    "error_body",
]
