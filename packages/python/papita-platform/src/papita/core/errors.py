"""Platform error model and the registry that maps exceptions to the API envelope.

Every error response has the shape (ADR-0005)::

    {"error": {"error_code": str, "message": str, "details": {...}, "correlation_id": str | None}}
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


class PlatformError(Exception):
    """Base for errors that are safe to render to API clients.

    ``expose=False`` keeps ``message`` and ``details`` out of the response and substitutes a
    generic message.
    """

    code: str = "PLATFORM_ERROR"
    http_status: int = 400
    default_message: str = "The request could not be completed."

    def __init__(
        self,
        message: str | None = None,
        *,
        code: str | None = None,
        http_status: int | None = None,
        details: Mapping[str, Any] | None = None,
        expose: bool = True,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self.message = message or self.default_message
        if code is not None:
            self.code = code
        if http_status is not None:
            self.http_status = http_status
        self.details: dict[str, Any] = dict(details or {})
        self.expose = expose
        self.headers: dict[str, str] = dict(headers or {})
        super().__init__(self.message)

    @property
    def public_message(self) -> str:
        """Message safe to show to the client."""
        return self.message if self.expose else self.default_message

    @property
    def public_details(self) -> dict[str, Any]:
        """Details safe to show to the client (empty when not exposed)."""
        return self.details if self.expose else {}


class BadRequestError(PlatformError):
    """Malformed request that passed schema validation."""

    code = "BAD_REQUEST"
    http_status = 400


class UnauthorizedError(PlatformError):
    """Missing or invalid credentials."""

    code = "UNAUTHORIZED"
    http_status = 401
    default_message = "Authentication required."


class ForbiddenError(PlatformError):
    """Authenticated but not permitted."""

    code = "FORBIDDEN"
    http_status = 403
    default_message = "You do not have permission to perform this action."


class NotFoundError(PlatformError):
    """Resource does not exist or is not visible to the caller."""

    code = "NOT_FOUND"
    http_status = 404
    default_message = "The requested resource was not found."


class ConflictError(PlatformError):
    """State conflict, e.g. a uniqueness or version violation."""

    code = "CONFLICT"
    http_status = 409
    default_message = "The request conflicts with the current state."


class ValidationFailedError(PlatformError):
    """Business validation failed (not schema validation)."""

    code = "VALIDATION_FAILED"
    http_status = 422
    default_message = "The request failed validation."


class RateLimitedError(PlatformError):
    """Too many requests."""

    code = "RATE_LIMITED"
    http_status = 429
    default_message = "Too many requests. Try again later."

    def __init__(self, retry_after_seconds: int, message: str | None = None) -> None:
        super().__init__(
            message,
            details={"retry_after_seconds": retry_after_seconds},
            headers={"Retry-After": str(max(1, retry_after_seconds))},
        )


class ServiceUnavailableError(PlatformError):
    """A dependency is unavailable; the client may retry."""

    code = "SERVICE_UNAVAILABLE"
    http_status = 503
    default_message = "The service is temporarily unavailable."


@dataclass(frozen=True, slots=True)
class ErrorMapping:
    """How a non-platform exception type renders."""

    http_status: int
    code: str
    message: str
    expose_message: bool = False


@dataclass
class ErrorRegistry:
    """Maps arbitrary exception types (e.g. domain errors) to envelope fields.

    Lookup walks the exception's MRO so registering a base class covers subclasses.
    """

    _mappings: dict[type[BaseException], ErrorMapping] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def register(
        self,
        exc_type: type[BaseException],
        *,
        http_status: int,
        code: str,
        message: str = "The request could not be completed.",
        expose_message: bool = False,
    ) -> None:
        """Register a mapping; ``expose_message`` renders ``str(exc)`` instead of ``message``."""
        if not 400 <= http_status <= 599:
            raise ValueError("http_status must be a 4xx or 5xx code")
        with self._lock:
            self._mappings[exc_type] = ErrorMapping(http_status, code, message, expose_message)

    def registered_types(self) -> tuple[type[BaseException], ...]:
        """Exception types with a mapping (used to install framework handlers)."""
        with self._lock:
            return tuple(self._mappings)

    def resolve(self, exc: BaseException) -> ErrorMapping | None:
        """Return the mapping for the closest registered ancestor of ``exc``."""
        for klass in type(exc).__mro__:
            mapping = self._mappings.get(klass)
            if mapping is not None:
                return mapping
        return None


def error_body(
    code: str,
    message: str,
    *,
    details: Mapping[str, Any] | None = None,
    correlation_id: str | None = None,
) -> dict[str, Any]:
    """Build the canonical error envelope."""
    return {
        "error": {
            "error_code": code,
            "message": message,
            "details": dict(details or {}),
            "correlation_id": correlation_id,
        }
    }
