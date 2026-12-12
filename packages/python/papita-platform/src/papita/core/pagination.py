"""Opaque cursor pagination with optional tamper protection."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from papita.core.errors import BadRequestError

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


class InvalidCursorError(BadRequestError):
    """The cursor is malformed or was tampered with."""

    code = "INVALID_CURSOR"
    default_message = "The pagination cursor is invalid."


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def encode_cursor(payload: Mapping[str, Any], *, key: bytes | None = None) -> str:
    """Encode ``payload`` as a URL-safe cursor; sign it when ``key`` is given."""
    body = json.dumps(dict(payload), sort_keys=True, separators=(",", ":"), default=str).encode()
    token = _b64(body)
    if key:
        sig = hmac.new(key, body, hashlib.sha256).digest()[:16]
        token = f"{token}.{_b64(sig)}"
    return token


def decode_cursor(cursor: str, *, key: bytes | None = None, max_length: int = 2048) -> dict[str, Any]:
    """Decode a cursor produced by :func:`encode_cursor`; raise on tampering."""
    if not cursor or len(cursor) > max_length:
        raise InvalidCursorError()
    body_part, _, sig_part = cursor.partition(".")
    try:
        body = _unb64(body_part)
        if key:
            expected = hmac.new(key, body, hashlib.sha256).digest()[:16]
            if not sig_part or not hmac.compare_digest(expected, _unb64(sig_part)):
                raise InvalidCursorError()
        elif sig_part:
            raise InvalidCursorError()
        value = json.loads(body)
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise InvalidCursorError() from exc
    if not isinstance(value, dict):
        raise InvalidCursorError()
    return value


@dataclass(frozen=True, slots=True)
class PageRequest:
    """Requested page; ``limit`` is clamped to ``[1, MAX_LIMIT]``."""

    limit: int = DEFAULT_LIMIT
    cursor: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "limit", max(1, min(int(self.limit), MAX_LIMIT)))


@dataclass(frozen=True, slots=True)
class PageResult[T]:
    """A page of items and the cursor for the next page (``None`` at the end)."""

    items: Sequence[T]
    next_cursor: str | None = None
    meta: Mapping[str, Any] = field(default_factory=dict)
