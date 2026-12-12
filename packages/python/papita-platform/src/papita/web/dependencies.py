"""FastAPI dependencies shared by every service."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header, Request

from papita.core.idempotency import validate_key
from papita.web.client_ip import TrustedProxies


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
