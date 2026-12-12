"""Canonical JSON, digests and JSON-safe conversion shared by plans, grants and the audit log."""

from __future__ import annotations

import dataclasses
import datetime as dt
import enum
import hashlib
import json
import math
import uuid
from collections.abc import Callable, Mapping
from pathlib import PurePath
from typing import Any

_MAX_DEPTH = 32
_MISSING = object()


def canonical_json(value: Any) -> str:
    """Deterministic JSON: sorted keys, no whitespace, UTF-8, no NaN/Infinity.

    Raises:
        TypeError: For values that are not plain JSON types.
        ValueError: For NaN or infinite floats.
    """
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def sha256_hex(text: str) -> str:
    """Hex SHA-256 of UTF-8 ``text``."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


_SCALARS: tuple[tuple[type[Any] | tuple[type[Any], ...], Callable[[Any], Any]], ...] = (
    ((type(None), bool, int, str), lambda v: v),
    (float, lambda v: v if math.isfinite(v) else str(v)),
    (enum.Enum, lambda v: to_jsonable(v.value)),
    ((dt.datetime, dt.date, dt.time), lambda v: v.isoformat()),
    ((uuid.UUID, PurePath), str),
    (bytes, lambda v: f"<bytes:{len(v)}>"),
)


def _object_fields(value: Any) -> Any:
    """Fields of a dataclass or pydantic-style model, else ``_MISSING``."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: getattr(value, f.name) for f in dataclasses.fields(value)}
    dump = getattr(value, "model_dump", None)
    return dump(mode="json") if callable(dump) else _MISSING


def to_jsonable(value: Any, *, _depth: int = 0) -> Any:
    """Convert common Python objects to plain JSON types.

    Unknown objects become ``"<TypeName>"`` rather than ``repr()`` so arbitrary object state
    (which may hold credentials) is never serialized by accident.
    """
    if _depth > _MAX_DEPTH:
        return "[TRUNCATED]"
    for types, convert in _SCALARS:
        if isinstance(value, types):
            return convert(value)
    nxt = _depth + 1
    if isinstance(value, Mapping):
        return {str(k): to_jsonable(v, _depth=nxt) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        items = sorted(value, key=repr) if isinstance(value, set | frozenset) else value
        return [to_jsonable(v, _depth=nxt) for v in items]
    fields = _object_fields(value)
    return f"<{type(value).__name__}>" if fields is _MISSING else to_jsonable(fields, _depth=nxt)
