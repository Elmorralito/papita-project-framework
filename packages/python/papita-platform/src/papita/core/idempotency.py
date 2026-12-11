"""Backend-neutral idempotency contract (ADR-0006).

A key is scoped by ``(tenant, principal, method, route_template, key)``. The request hash
covers the canonical JSON body plus path parameters, so the same key with a different
payload is a conflict rather than a silent replay.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from papita.core.errors import ConflictError, PlatformError

KEY_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
NO_TENANT = "00000000-0000-0000-0000-000000000000"
MAX_TENANT_ID_LENGTH = 64
MAX_PRINCIPAL_ID_LENGTH = 128
MAX_METHOD_LENGTH = 8
MAX_ROUTE_LENGTH = 256


class IdempotencyKeyRequiredError(PlatformError):
    """Unsafe request without a valid ``Idempotency-Key`` header."""

    code = "IDEMPOTENCY_KEY_REQUIRED"
    http_status = 428
    default_message = "An Idempotency-Key header (8-128 chars of [A-Za-z0-9._:-]) is required."


class IdempotencyKeyReusedError(ConflictError):
    """Same key, different request payload."""

    code = "IDEMPOTENCY_KEY_REUSED"
    default_message = "This Idempotency-Key was already used with a different request."


class IdempotencyInProgressError(ConflictError):
    """A request with this key is still being processed."""

    code = "IDEMPOTENCY_IN_PROGRESS"
    default_message = "A request with this Idempotency-Key is still in progress."


def validate_key(key: str | None) -> str:
    """Return ``key`` if well-formed, else raise :class:`IdempotencyKeyRequiredError`."""
    if not key or not KEY_PATTERN.fullmatch(key):
        raise IdempotencyKeyRequiredError()
    return key


@dataclass(frozen=True, slots=True)
class IdempotencyScope:
    """Identity of one idempotent operation."""

    tenant_id: str
    principal_id: str
    method: str
    route: str
    key: str

    def __post_init__(self) -> None:
        validate_key(self.key)
        object.__setattr__(self, "method", self.method.upper())
        if not self.route.startswith("/") or len(self.route) > MAX_ROUTE_LENGTH:
            raise ValueError("route must be a route template starting with '/'")
        if not self.tenant_id or not self.principal_id:
            raise ValueError("tenant_id and principal_id are required (use NO_TENANT for none)")
        for name, value, limit in (
            ("tenant_id", self.tenant_id, MAX_TENANT_ID_LENGTH),
            ("principal_id", self.principal_id, MAX_PRINCIPAL_ID_LENGTH),
            ("method", self.method, MAX_METHOD_LENGTH),
        ):
            if len(value) > limit:
                raise ValueError(f"{name} must be at most {limit} characters")

    def lock_name(self) -> str:
        """Stable string used for advisory locks and cache keys."""
        return "|".join((self.tenant_id, self.principal_id, self.method, self.route, self.key))


def request_hash(body: Any, path_params: Mapping[str, Any] | None = None) -> str:
    """SHA-256 over canonical JSON of the body and path parameters."""
    canonical = json.dumps(
        {"body": body, "path": dict(path_params or {})},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class StoredResponse:
    """Response persisted for replay."""

    status_code: int
    body: Any
    headers: Mapping[str, str] = field(default_factory=dict)


class IdempotencyStore(Protocol):
    """Port implemented by the Postgres and Redis stores."""

    def begin(self, scope: IdempotencyScope, req_hash: str) -> StoredResponse | None:
        """Return a stored response to replay, ``None`` to proceed, or raise a conflict."""
        ...

    def complete(self, scope: IdempotencyScope, req_hash: str, response: StoredResponse) -> None:
        """Persist the response for ``scope``."""
        ...


def run_idempotent(
    store: IdempotencyStore,
    scope: IdempotencyScope,
    req_hash: str,
    execute: Callable[[], StoredResponse],
) -> tuple[StoredResponse, bool]:
    """Execute once per scope; returns ``(response, replayed)``."""
    stored = store.begin(scope, req_hash)
    if stored is not None:
        return stored, True
    response = execute()
    store.complete(scope, req_hash, response)
    return response, False
