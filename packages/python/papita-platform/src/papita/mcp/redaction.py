"""Recursive secret redaction for tool arguments, results and audit entries."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from papita.core.logging import DEFAULT_REDACTION_RULES, REDACTED, RedactionRule
from papita.core.logging import redact as redact_text

SECRET_KEY_FRAGMENTS: tuple[str, ...] = (
    "password",
    "passwd",
    "passphrase",
    "secret",
    "token",
    "apikey",
    "authorization",
    "cookie",
    "privatekey",
    "accesskey",
    "credential",
    "sessionid",
    "signingkey",
)
"""Compact (lower-case, alphanumeric-only) key fragments whose values are always masked."""

STRING_REDACTION_RULES: tuple[RedactionRule, ...] = (
    (
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----", re.DOTALL),
        REDACTED,
    ),
    *DEFAULT_REDACTION_RULES,
)
"""Rules applied to every string value (PEM keys, bearer/JWT tokens, DSN passwords, ``key=value``)."""

_MAX_DEPTH = 32


def _compact(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", key.lower())


def is_secret_key(key: object, *, extra_keys: Iterable[str] = (), allow_keys: Iterable[str] = ()) -> bool:
    """True when ``key`` looks like it names a secret."""
    compact = _compact(str(key))
    if compact in {_compact(k) for k in allow_keys}:
        return False
    fragments = (*SECRET_KEY_FRAGMENTS, *(_compact(k) for k in extra_keys))
    return any(fragment and fragment in compact for fragment in fragments)


def redact(
    obj: Any,
    *,
    extra_keys: Iterable[str] = (),
    allow_keys: Iterable[str] = (),
) -> Any:
    """Return a copy of ``obj`` with secrets masked.

    Values under secret-looking keys (see :data:`SECRET_KEY_FRAGMENTS`) become ``[REDACTED]``
    whatever their type; ``None`` and empty strings are kept so "not set" stays visible.
    Every string is also scrubbed of bearer/JWT/PEM/DSN-password fragments. ``allow_keys``
    exempts exact key names (compared case- and punctuation-insensitively), e.g. ``max_tokens``.
    Nesting deeper than 32 levels is replaced by ``[TRUNCATED]``.
    """
    extra = tuple(extra_keys)
    allow = tuple(allow_keys)

    def walk(value: Any, depth: int) -> Any:
        if depth > _MAX_DEPTH:
            return "[TRUNCATED]"
        if isinstance(value, str):
            return redact_text(value, STRING_REDACTION_RULES)
        if isinstance(value, Mapping):
            out: dict[Any, Any] = {}
            for key, item in value.items():
                unset = item is None or (isinstance(item, str) and not item)
                if not unset and is_secret_key(key, extra_keys=extra, allow_keys=allow):
                    out[key] = REDACTED
                else:
                    out[key] = walk(item, depth + 1)
            return out
        if isinstance(value, list):
            return [walk(item, depth + 1) for item in value]
        if isinstance(value, tuple):
            return tuple(walk(item, depth + 1) for item in value)
        return value

    return walk(obj, 0)
