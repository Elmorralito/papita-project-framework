"""Exception handlers that render every error in the platform envelope (ADR-0005)."""

from __future__ import annotations

import logging
from http import HTTPStatus
from typing import Any, cast

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from papita.core import context
from papita.core.errors import ErrorRegistry, PlatformError, error_body

logger = logging.getLogger("papita.web.errors")

_STATUS_CODES: dict[int, str] = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    406: "NOT_ACCEPTABLE",
    409: "CONFLICT",
    413: "PAYLOAD_TOO_LARGE",
    415: "UNSUPPORTED_MEDIA_TYPE",
    422: "VALIDATION_ERROR",
    428: "PRECONDITION_REQUIRED",
    429: "RATE_LIMITED",
    503: "SERVICE_UNAVAILABLE",
}


def _respond(
    status: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        error_body(code, message, details=details, correlation_id=context.correlation_id_var.get()),
        status_code=status,
        headers={"cache-control": "no-store", **(headers or {})},
    )


async def _platform_error(_: Request, raw: Exception) -> JSONResponse:
    exc = cast(PlatformError, raw)
    if exc.http_status >= 500:
        logger.error("platform error %s", exc.code, exc_info=exc)
    return _respond(exc.http_status, exc.code, exc.public_message, exc.public_details, exc.headers)


async def _validation_error(_: Request, raw: Exception) -> JSONResponse:
    exc = cast(RequestValidationError, raw)
    errors = [
        {"loc": list(err.get("loc", ())), "msg": err.get("msg", ""), "type": err.get("type", "")}
        for err in exc.errors()
    ]
    return _respond(422, "VALIDATION_ERROR", "The request is invalid.", {"errors": errors})


async def _http_exception(_: Request, raw: Exception) -> JSONResponse:
    exc = cast(StarletteHTTPException, raw)
    status = exc.status_code
    code = _STATUS_CODES.get(status, "HTTP_ERROR")
    try:
        phrase = HTTPStatus(status).phrase
    except ValueError:
        phrase = "Error"
    message = exc.detail if isinstance(exc.detail, str) and status < 500 else phrase
    return _respond(status, code, message, headers=dict(exc.headers or {}))


def _registry_handler(registry: ErrorRegistry) -> Any:
    async def handler(_: Request, exc: Exception) -> JSONResponse:
        mapping = registry.resolve(exc)
        if mapping is None:  # pragma: no cover - only installed for registered types
            return await _unhandled(_, exc)
        if mapping.http_status >= 500:
            logger.error("mapped error %s", mapping.code, exc_info=exc)
        message = str(exc) if mapping.expose_message and str(exc) else mapping.message
        return _respond(mapping.http_status, mapping.code, message)

    return handler


async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
    logger.error("unhandled exception", exc_info=exc)
    return _respond(500, "INTERNAL_ERROR", "An unexpected error occurred.")


def install_error_handlers(app: FastAPI, registry: ErrorRegistry | None = None) -> None:
    """Install envelope handlers. Registry types must be registered before this call."""
    app.add_exception_handler(PlatformError, _platform_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(StarletteHTTPException, _http_exception)
    if registry is not None:
        handler = _registry_handler(registry)
        for exc_type in registry.registered_types():
            if issubclass(exc_type, Exception):
                app.add_exception_handler(exc_type, handler)
    app.add_exception_handler(Exception, _unhandled)
