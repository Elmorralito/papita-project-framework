"""Pure-ASGI middleware (no BaseHTTPMiddleware: keeps streaming and ContextVars intact)."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from starlette.datastructures import URL, Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.responses import RedirectResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from papita.core import context
from papita.core.errors import error_body
from papita.core.idempotency import KEY_PATTERN

logger = logging.getLogger("papita.web")

CORRELATION_HEADER = "x-correlation-id"
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


async def send_error(
    send: Send, status: int, code: str, message: str, *, headers: dict[str, str] | None = None
) -> None:
    """Emit an envelope error response from middleware."""
    body = json.dumps(error_body(code, message, correlation_id=context.correlation_id_var.get())).encode()
    raw_headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
        (b"cache-control", b"no-store"),
        (b"x-content-type-options", b"nosniff"),
    ]
    raw_headers += [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    await send({"type": "http.response.start", "status": status, "headers": raw_headers})
    await send({"type": "http.response.body", "body": body})


class CorrelationMiddleware:
    """Binds correlation and idempotency ids to the request context and echoes the former."""

    def __init__(self, app: ASGIApp, header: str = CORRELATION_HEADER) -> None:
        self.app = app
        self.header = header.lower()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        correlation_id = context.ensure_correlation_id(headers.get(self.header))
        idem = headers.get("idempotency-key")
        idem = idem if idem and KEY_PATTERN.fullmatch(idem) else None
        scope.setdefault("state", {})["correlation_id"] = correlation_id

        started = False

        async def send_wrapper(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                MutableHeaders(scope=message).setdefault(self.header, correlation_id)
            await send(message)

        with context.bind(correlation_id=correlation_id, idempotency_key=idem):
            try:
                await self.app(scope, receive, send_wrapper)
            except Exception:
                # Starlette renders catch-all handlers outside this middleware, where the
                # correlation id is gone; render the opaque 500 here instead.
                if started:
                    raise
                logger.exception("unhandled exception")
                await send_error(send_wrapper, 500, "INTERNAL_ERROR", "An unexpected error occurred.")


def _under(path: str, prefix: str) -> bool:
    """True when ``path`` is ``prefix`` or below it (whole path segments only)."""
    return path == prefix or path.startswith(prefix.rstrip("/") + "/")


class _BodyTooLargeError(HTTPException):
    """Raised from ``receive``; an HTTPException so frameworks re-raise it as a 413."""

    def __init__(self) -> None:
        super().__init__(413, "The request body is too large.")


class BodySizeLimitMiddleware:
    """Rejects request bodies above ``max_bytes`` (counted in bytes, streamed or not)."""

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = Headers(scope=scope).get("content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > self.max_bytes):
            await send_error(send, 413, "PAYLOAD_TOO_LARGE", "The request body is too large.")
            return

        received = 0
        started = False

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise _BodyTooLargeError
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _BodyTooLargeError:
            if started:
                raise
            await send_error(send, 413, "PAYLOAD_TOO_LARGE", "The request body is too large.")


@dataclass(frozen=True, slots=True)
class SecurityHeadersConfig:
    """Response security headers."""

    hsts: bool = False
    hsts_max_age: int = 31_536_000
    api_prefix: str = "/api"
    frame_options: str = "DENY"
    referrer_policy: str = "strict-origin-when-cross-origin"
    permissions_policy: str = "camera=(), microphone=(), geolocation=(), payment=()"
    content_security_policy: str = "default-src 'none'; frame-ancestors 'none'"


def _host_name(raw: str | None) -> str | None:
    """Return the lower-cased host of a ``Host`` header without its port.

    Returns ``None`` for a missing or malformed value, so the request fails closed.

    Args:
        raw: The raw ``Host`` header value, or ``None`` when absent.

    Returns:
        The host name, or ``None`` when the header cannot be parsed.
    """
    if not raw:
        return None
    if raw.startswith("["):
        end = raw.find("]")
        if end <= 1:
            return None
        rest = raw[end + 1 :]
        if rest and not (rest.startswith(":") and rest[1:].isdigit()):
            return None
        return raw[1:end].lower()
    host, _, port = raw.partition(":")
    if ":" in port or (port and not port.isdigit()) or not host:
        return None
    return host.lower()


class TrustedHostMiddleware:
    """Allow only listed ``Host`` values; reject the rest in the platform envelope (G13).

    Matches Starlette's ``TrustedHostMiddleware``: exact names, ``*.suffix`` wildcards, and a
    ``www.`` redirect when the bare host is not listed. The difference is the rejection. Starlette
    answers with a plain-text 400, which breaks the envelope rule; this answers with
    ``BAD_REQUEST`` in the envelope. Websocket rejections close the socket with policy code 1008.

    Args:
        app: The downstream ASGI application.
        allowed_hosts: Exact host names or ``*.suffix`` wildcards. ``*`` allows any host.
        www_redirect: Redirect a bare host to its ``www.`` form when only that form is listed.

    Raises:
        ValueError: If a wildcard is not of the form ``*.example.com``.
    """

    def __init__(self, app: ASGIApp, *, allowed_hosts: Iterable[str], www_redirect: bool = True) -> None:
        patterns = [pattern.lower() for pattern in allowed_hosts]
        for pattern in patterns:
            is_wildcard = pattern.startswith("*") and pattern != "*"
            if "*" in pattern[1:] or (is_wildcard and not pattern.startswith("*.")):
                raise ValueError("Domain wildcard patterns must be like '*.example.com'.")
        self.app = app
        self.allowed_hosts = patterns
        self.allow_any = "*" in patterns
        self.www_redirect = www_redirect

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self.allow_any or scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        host = _host_name(Headers(scope=scope).get("host"))
        if host is None:
            await self._reject(scope, receive, send)
            return

        found_www_redirect = False
        for pattern in self.allowed_hosts:
            if host == pattern or (pattern.startswith("*") and host.endswith(pattern[1:])):
                await self.app(scope, receive, send)
                return
            if f"www.{host}" == pattern:
                found_www_redirect = True

        if found_www_redirect and self.www_redirect and scope["type"] == "http":
            url = URL(scope=scope)
            await RedirectResponse(url=str(url.replace(netloc=f"www.{url.netloc}")))(scope, receive, send)
            return
        await self._reject(scope, receive, send)

    async def _reject(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        await send_error(send, 400, "BAD_REQUEST", "Invalid host header")


class SecurityHeadersMiddleware:
    """Adds conservative security headers; ``Cache-Control: no-store`` on API responses."""

    def __init__(self, app: ASGIApp, config: SecurityHeadersConfig | None = None) -> None:
        self.app = app
        self.config = config or SecurityHeadersConfig()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        cfg = self.config
        is_api = _under(scope["path"], cfg.api_prefix)

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("x-content-type-options", "nosniff")
                headers.setdefault("x-frame-options", cfg.frame_options)
                headers.setdefault("referrer-policy", cfg.referrer_policy)
                headers.setdefault("permissions-policy", cfg.permissions_policy)
                headers.setdefault("cross-origin-opener-policy", "same-origin")
                headers.setdefault("cross-origin-resource-policy", "same-origin")
                if is_api:
                    headers.setdefault("content-security-policy", cfg.content_security_policy)
                    headers.setdefault("cache-control", "no-store")
                if cfg.hsts:
                    headers.setdefault(
                        "strict-transport-security", f"max-age={cfg.hsts_max_age}; includeSubDomains"
                    )
            await send(message)

        await self.app(scope, receive, send_wrapper)


@dataclass(frozen=True, slots=True)
class CsrfConfig:
    """Cookie-CSRF policy for unsafe requests authenticated by cookie."""

    cookie_names: frozenset[str]
    trusted_origins: frozenset[str] = field(default_factory=frozenset)
    allow_same_site: bool = False
    require_origin: bool = True
    exempt_paths: tuple[str, ...] = ()


def _origin_of(url: str | None) -> str | None:
    if not url:
        return None
    parts = urlsplit(url)
    if not parts.scheme or not parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc}".lower()


class CookieCsrfMiddleware:
    """Rejects cross-site unsafe requests that would ride on a session cookie.

    Requests that carry none of ``cookie_names`` are exempt (not cookie-authenticated),
    whatever other credentials such as ``Authorization: Bearer`` they send. Signals checked
    in order: ``Sec-Fetch-Site``, ``Origin``, ``Referer``. The ``Host`` header is never trusted.
    """

    def __init__(self, app: ASGIApp, config: CsrfConfig) -> None:
        self.app = app
        self.config = config

    def _verdict(self, scope: Scope) -> str | None:  # noqa: PLR0911 - ordered policy checks
        cfg = self.config
        if scope["method"] not in UNSAFE_METHODS:
            return None
        if any(_under(scope["path"], p) for p in cfg.exempt_paths):
            return None
        headers = Headers(scope=scope)
        cookie_header = headers.get("cookie", "")
        cookie_names = {part.split("=", 1)[0].strip() for part in cookie_header.split(";") if "=" in part}
        if not cookie_names & cfg.cookie_names:
            return None
        site = (headers.get("sec-fetch-site") or "").lower()
        if site == "cross-site":
            return "cross-site request"
        if site == "same-site" and not cfg.allow_same_site:
            return "same-site request from a sibling origin"
        if site in {"same-origin", "none"}:
            return None
        origin = (headers.get("origin") or "").lower() or _origin_of(headers.get("referer"))
        if origin:
            return None if origin in cfg.trusted_origins else "untrusted origin"
        return "missing origin" if cfg.require_origin else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            reason = self._verdict(scope)
            if reason is not None:
                logger.warning("csrf rejected", extra={"reason": reason, "path": scope["path"]})
                await send_error(send, 403, "CSRF_REJECTED", "Cross-site request rejected.")
                return
        await self.app(scope, receive, send)


class MetricsMiddleware:
    """Prometheus request metrics labelled by route *template* (bounded cardinality)."""

    def __init__(self, app: ASGIApp, metrics: Any, *, skip_paths: Iterable[str] = ()) -> None:
        self.app = app
        self.metrics = metrics
        self.skip_paths = tuple(skip_paths)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or any(_under(scope["path"], p) for p in self.skip_paths):
            await self.app(scope, receive, send)
            return
        start = time.perf_counter()
        status = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            self.metrics.observe(scope["method"], route_template(scope), status, time.perf_counter() - start)


def route_template(scope: Scope) -> str:
    """Matched route template including router prefixes, or ``unmatched``.

    Newer FastAPI keeps included routers lazily, so ``scope["route"].path`` lacks the
    include prefix; the matched include context carries it.
    """
    path = str(getattr(scope.get("route"), "path", "") or "")
    if not path:
        return "unmatched"
    included = (scope.get("fastapi") or {}).get("included_router")
    prefix = str(getattr(getattr(included, "include_context", None), "prefix", "") or "")
    return path if path.startswith(prefix) else prefix + path
