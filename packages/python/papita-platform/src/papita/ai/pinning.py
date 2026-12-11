"""httpx transports that pin connections to SSRF-validated IP addresses.

DNS rebinding defeats "validate the hostname, then let the HTTP client resolve it
again": the second lookup can return an internal address. These transports instead
rewrite every request to connect to an address from a :class:`ResolvedTarget`, while
keeping the original ``Host`` header and using the original hostname for TLS SNI and
certificate verification (httpcore's ``sni_hostname`` request extension). The
certificate is therefore still verified against the real hostname.

Requests whose scheme/host/port differ from the pinned target (for example a
redirect or a mistakenly built URL) are refused. When an :class:`OutboundPolicy` and a
``ttl`` are given, the target is re-resolved and re-validated after ``ttl`` seconds so
legitimate IP rotation is picked up without ever trusting an unchecked address.

Clients built on these transports must use ``trust_env=False``: environment proxies
would otherwise be mounted ahead of the transport and bypass pinning.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable

from papita.core._optional import require

require("httpx", extra="ai")

import httpx  # noqa: E402

from papita.ai.errors import UnsafeURLError  # noqa: E402
from papita.ai.guard import (  # noqa: E402
    DEFAULT_PORTS,
    IPAddress,
    OutboundPolicy,
    ResolvedTarget,
    normalize_host,
)

DEFAULT_PIN_TTL_SECONDS = 300.0


def _check_request(request: httpx.Request, target: ResolvedTarget) -> None:
    scheme = request.url.scheme
    try:
        host = normalize_host(request.url.host)
    except UnsafeURLError:
        raise UnsafeURLError("request host does not match the pinned target") from None
    port = request.url.port or DEFAULT_PORTS.get(scheme, -1)
    if (scheme, host, port) != (target.scheme, target.host, target.port):
        raise UnsafeURLError("request host does not match the pinned target")


def pin_request(request: httpx.Request, target: ResolvedTarget, address: IPAddress) -> httpx.Request:
    """Return a copy of ``request`` that connects to ``address`` but keeps Host/SNI."""
    headers = request.headers.copy()
    headers["Host"] = target.host_header
    extensions = dict(request.extensions)
    if target.scheme == "https" and not target.ip_literal:
        extensions["sni_hostname"] = target.host
    return httpx.Request(
        request.method,
        request.url.copy_with(host=str(address)),
        headers=headers,
        stream=request.stream,
        extensions=extensions,
    )


class _PinBase:
    def __init__(
        self,
        target: ResolvedTarget,
        *,
        policy: OutboundPolicy | None,
        ttl: float | None,
        clock: Callable[[], float],
        validate_target: Callable[[ResolvedTarget], None] | None = None,
    ) -> None:
        if ttl is not None and ttl <= 0:
            raise ValueError("ttl must be positive")
        if not target.addresses:
            raise UnsafeURLError("pinned target has no validated addresses")
        self._target = target
        self._policy = policy
        self._ttl = ttl
        self._clock = clock
        self._validate_target = validate_target
        self._resolved_at = clock()

    @property
    def target(self) -> ResolvedTarget:
        """The currently pinned target."""
        return self._target

    def _expired(self) -> bool:
        return (
            self._policy is not None
            and self._ttl is not None
            and self._clock() - self._resolved_at >= self._ttl
        )

    def _refresh(self, target: ResolvedTarget) -> None:
        if (target.scheme, target.host, target.port) != (
            self._target.scheme,
            self._target.host,
            self._target.port,
        ):  # pragma: no cover - the policy re-validates the same URL
            raise UnsafeURLError("re-resolved target changed identity")
        if self._validate_target is not None:
            self._validate_target(target)
        self._target = target
        self._resolved_at = self._clock()


class PinnedAsyncTransport(_PinBase, httpx.AsyncBaseTransport):
    """Async transport that only connects to the validated addresses of one target.

    Args:
        target: Result of :func:`~papita.ai.guard.validate_outbound_url`.
        inner: Transport that performs I/O (defaults to ``httpx.AsyncHTTPTransport``).
        policy: Policy used to re-resolve and re-validate after ``ttl`` seconds.
        ttl: Seconds before re-resolution; ``None`` pins forever.
        clock: Monotonic clock (injectable for tests).
        validate_target: Extra check run on every re-resolved target before it is
            adopted; raise to refuse it (the previous target is not reused either,
            because the next request re-resolves again).
    """

    def __init__(
        self,
        target: ResolvedTarget,
        *,
        inner: httpx.AsyncBaseTransport | None = None,
        policy: OutboundPolicy | None = None,
        ttl: float | None = DEFAULT_PIN_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        validate_target: Callable[[ResolvedTarget], None] | None = None,
    ) -> None:
        super().__init__(target, policy=policy, ttl=ttl, clock=clock, validate_target=validate_target)
        self._inner = inner if inner is not None else httpx.AsyncHTTPTransport()
        self._refresh_lock: asyncio.Lock | None = None

    async def _current(self) -> ResolvedTarget:
        if not self._expired():
            return self._target
        if self._refresh_lock is None:
            self._refresh_lock = asyncio.Lock()
        async with self._refresh_lock:
            if self._expired() and self._policy is not None:
                fresh = await asyncio.to_thread(self._policy.validate, self._target.url)
                self._refresh(fresh)
        return self._target

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """Send ``request`` to the first reachable validated address."""
        target = await self._current()
        _check_request(request, target)
        *fallbacks, last = target.addresses
        for address in fallbacks:
            try:
                return await self._inner.handle_async_request(pin_request(request, target, address))
            except httpx.ConnectError:
                continue
        return await self._inner.handle_async_request(pin_request(request, target, last))

    async def aclose(self) -> None:
        """Close the inner transport."""
        await self._inner.aclose()


class PinnedTransport(_PinBase, httpx.BaseTransport):
    """Synchronous counterpart of :class:`PinnedAsyncTransport`."""

    def __init__(
        self,
        target: ResolvedTarget,
        *,
        inner: httpx.BaseTransport | None = None,
        policy: OutboundPolicy | None = None,
        ttl: float | None = DEFAULT_PIN_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        validate_target: Callable[[ResolvedTarget], None] | None = None,
    ) -> None:
        super().__init__(target, policy=policy, ttl=ttl, clock=clock, validate_target=validate_target)
        self._inner = inner if inner is not None else httpx.HTTPTransport()
        self._lock = threading.Lock()

    def _current(self) -> ResolvedTarget:
        with self._lock:
            if self._expired() and self._policy is not None:
                self._refresh(self._policy.validate(self._target.url))
            return self._target

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        """Send ``request`` to the first reachable validated address."""
        target = self._current()
        _check_request(request, target)
        *fallbacks, last = target.addresses
        for address in fallbacks:
            try:
                return self._inner.handle_request(pin_request(request, target, address))
            except httpx.ConnectError:
                continue
        return self._inner.handle_request(pin_request(request, target, last))

    def close(self) -> None:
        """Close the inner transport."""
        self._inner.close()


def pinned_async_client(
    target: ResolvedTarget,
    *,
    timeout: float,
    policy: OutboundPolicy | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    ttl: float | None = DEFAULT_PIN_TTL_SECONDS,
    headers: dict[str, str] | None = None,
    validate_target: Callable[[ResolvedTarget], None] | None = None,
) -> httpx.AsyncClient:
    """Build an ``AsyncClient`` pinned to ``target`` (no redirects, no env proxies).

    Args:
        target: Validated target to pin to.
        timeout: Client timeout in seconds.
        policy: Policy used to re-resolve and re-validate after ``ttl`` seconds.
        transport: Inner transport performing I/O.
        ttl: Seconds before re-resolution; ``None`` pins forever.
        headers: Default request headers.
        validate_target: Extra check for re-resolved targets (see
            :class:`PinnedAsyncTransport`).

    Returns:
        The pinned client.
    """
    return httpx.AsyncClient(
        transport=PinnedAsyncTransport(
            target, inner=transport, policy=policy, ttl=ttl, validate_target=validate_target
        ),
        timeout=httpx.Timeout(timeout),
        follow_redirects=False,
        trust_env=False,
        headers=headers,
    )
