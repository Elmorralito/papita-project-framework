"""FastAPI dependencies shared by every service."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Literal, cast

from fastapi import Depends, Header, Request

from papita.core.errors import ForbiddenError
from papita.core.idempotency import validate_key
from papita.web.client_ip import TrustedProxies

NetworkZone = Literal["public", "vpn", "lan"]
NETWORK_ZONES: frozenset[str] = frozenset({"public", "vpn", "lan"})


def idempotency_key(
    key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> str:
    """Require a well-formed ``Idempotency-Key`` (428 otherwise)."""
    return validate_key(key)


IdempotencyKey = Annotated[str, Depends(idempotency_key)]


def client_ip(request: Request) -> str | None:
    """Originating client IP, honouring only the app's trusted proxies.

    Repeated ``X-Forwarded-For`` lines are one list (RFC 9110 §5.3), so a trusted proxy that
    adds its own line cannot be overridden by a line the client sent first.
    """
    proxies: TrustedProxies = getattr(request.app.state, "trusted_proxies", TrustedProxies())
    peer = request.client.host if request.client else None
    forwarded_for = ",".join(request.headers.getlist("x-forwarded-for")) or None
    return proxies.client_ip(peer, forwarded_for)


ClientIp = Annotated[str | None, Depends(client_ip)]


def access_zone(request: Request) -> NetworkZone:
    """Verified network zone (``public``, ``vpn`` or ``lan``) stamped by a trusted proxy.

    Reads ``X-Papita-Zone`` only when the immediate peer belongs to ``trusted_proxies`` and
    exactly one header line is present with a recognised zone value; fails closed with
    :class:`ForbiddenError` (``UNTRUSTED_NETWORK_ZONE``) otherwise.
    """
    proxies: TrustedProxies = getattr(request.app.state, "trusted_proxies", TrustedProxies())
    peer = request.client.host if request.client else None
    if not proxies.is_trusted(peer):
        raise ForbiddenError("Network zone could not be verified.", code="UNTRUSTED_NETWORK_ZONE")
    values = request.headers.getlist("x-papita-zone")
    if len(values) != 1:
        raise ForbiddenError("Network zone could not be verified.", code="UNTRUSTED_NETWORK_ZONE")
    normalised = values[0].strip().lower()
    if normalised not in NETWORK_ZONES:
        raise ForbiddenError("Network zone could not be verified.", code="UNTRUSTED_NETWORK_ZONE")
    return cast("NetworkZone", normalised)


AccessZone = Annotated[NetworkZone, Depends(access_zone)]


def require_zones(*allowed: NetworkZone) -> Callable[[AccessZone], NetworkZone]:
    """Build a FastAPI dependency restricting a route or router to ``allowed`` network zones."""
    if not allowed:
        raise ValueError("at least one allowed network zone is required")
    invalid = [zone for zone in allowed if zone not in NETWORK_ZONES]
    if invalid:
        raise ValueError(f"unknown network zone(s): {invalid}")
    allowed_set: frozenset[NetworkZone] = frozenset(allowed)

    def _guard(zone: AccessZone) -> NetworkZone:
        if zone not in allowed_set:
            raise ForbiddenError(
                "This endpoint is not available from the current network zone.",
                code="NETWORK_ZONE_FORBIDDEN",
            )
        return zone

    return _guard
