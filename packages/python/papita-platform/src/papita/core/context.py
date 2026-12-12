"""Request-scoped context propagated through ContextVars."""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Any

correlation_id_var: ContextVar[str | None] = ContextVar("papita_correlation_id", default=None)
idempotency_key_var: ContextVar[str | None] = ContextVar("papita_idempotency_key", default=None)
tenant_id_var: ContextVar[str | None] = ContextVar("papita_tenant_id", default=None)
principal_id_var: ContextVar[str | None] = ContextVar("papita_principal_id", default=None)

_VARS: dict[str, ContextVar[str | None]] = {
    "correlation_id": correlation_id_var,
    "idempotency_key": idempotency_key_var,
    "tenant_id": tenant_id_var,
    "principal_id": principal_id_var,
}

CORRELATION_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{8,128}$")


def new_correlation_id() -> str:
    """Generate a fresh correlation id."""
    return uuid.uuid4().hex


def ensure_correlation_id(candidate: str | None) -> str:
    """Accept a client-supplied id only if it is well-formed; otherwise generate one."""
    if candidate and CORRELATION_ID_PATTERN.fullmatch(candidate):
        return candidate
    return new_correlation_id()


def snapshot() -> dict[str, str | None]:
    """Current context values (used by log filters and the outbox writer)."""
    return {name: var.get() for name, var in _VARS.items()}


@contextmanager
def bind(**values: Any) -> Iterator[None]:
    """Bind context values for the duration of the block; unknown keys raise."""
    unknown = set(values) - set(_VARS)
    if unknown:
        raise KeyError(f"unknown context keys: {sorted(unknown)}")
    tokens: list[tuple[ContextVar[str | None], Token[str | None]]] = []
    try:
        for name, value in values.items():
            var = _VARS[name]
            tokens.append((var, var.set(None if value is None else str(value))))
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)
