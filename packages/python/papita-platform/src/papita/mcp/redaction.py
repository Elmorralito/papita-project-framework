"""Recursive secret redaction for tool arguments, results and audit entries."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from papita.core.logging import DEFAULT_REDACTION_RULES, PROVIDER_TOKEN_RULES, REDACTED, RedactionRule
from papita.core.logging import redact as redact_text
from papita.plugins.deadletter import CARD_PLACEHOLDER, is_plausible_card_number, mask_card_numbers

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

SECRET_KEY_SEGMENTS: frozenset[str] = frozenset(
    {"pwd", "pass", "auth", "jwt", "otp", "card", "pan", "cvv", "cvc"}
)
"""Short names masked only as a whole key segment (``user_pwd``, ``authToken``, ``X-Auth``,
``cardNumber``), so words that merely contain them (``path``, ``author``, ``bypass``,
``pandas``, ``cardinality``) stay visible."""

STRING_REDACTION_RULES: tuple[RedactionRule, ...] = (
    (
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----", re.DOTALL),
        REDACTED,
    ),
    *DEFAULT_REDACTION_RULES,
    *PROVIDER_TOKEN_RULES,
)
"""Rules applied to every string value (PEM keys, bearer/JWT tokens, DSN passwords, ``key=value``,
provider credential shapes)."""

_MAX_DEPTH = 32
_CARD_INT_MIN = 10**12
_CARD_INT_LIMIT = 10**19


def _compact(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", key.lower())


def _segments(key: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", key)
    spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", spaced)
    return [segment for segment in re.split(r"[^a-z0-9]+", spaced.lower()) if segment]


def is_secret_key(key: object, *, extra_keys: Iterable[str] = (), allow_keys: Iterable[str] = ()) -> bool:
    """True when ``key`` looks like it names a secret."""
    compact = _compact(str(key))
    if compact in {_compact(k) for k in allow_keys}:
        return False
    fragments = (*SECRET_KEY_FRAGMENTS, *(_compact(k) for k in extra_keys))
    if any(fragment and fragment in compact for fragment in fragments):
        return True
    return not SECRET_KEY_SEGMENTS.isdisjoint(_segments(str(key)))


def _redact_scalar(value: str | int) -> str | int:
    if isinstance(value, str):
        return mask_card_numbers(redact_text(value, STRING_REDACTION_RULES), whole_run=True)
    if isinstance(value, bool) or not _CARD_INT_MIN <= abs(value) < _CARD_INT_LIMIT:
        return value
    return CARD_PLACEHOLDER if is_plausible_card_number(str(abs(value))) else value


def redact(
    obj: Any,
    *,
    extra_keys: Iterable[str] = (),
    allow_keys: Iterable[str] = (),
) -> Any:
    """Return a copy of ``obj`` with secrets masked.

    Values under secret-looking keys (see :data:`SECRET_KEY_FRAGMENTS` and
    :data:`SECRET_KEY_SEGMENTS`) become ``[REDACTED]`` whatever their type; ``None`` and
    empty strings are kept so "not set" stays visible. Every string is also scrubbed of
    bearer/JWT/PEM/DSN-password fragments and provider credential shapes. In digit runs,
    only whole digit groups forming a Luhn-valid 13-19 digit number with a card-network
    leading digit (2-6) are masked, with a short expiry/CVV tail (see
    :func:`papita.plugins.deadletter.mask_card_numbers` with ``whole_run=True``), so long
    numeric identifiers stay visible; integers passing the same check
    (:func:`papita.plugins.deadletter.is_plausible_card_number`) are masked too. The rest
    of each string keeps its original characters. ``allow_keys`` exempts exact key names
    (compared case- and punctuation-insensitively), e.g. ``max_tokens``. Nesting deeper
    than 32 levels is replaced by ``[TRUNCATED]``.
    """
    extra = tuple(extra_keys)
    allow = tuple(allow_keys)

    def walk(value: Any, depth: int) -> Any:
        if depth > _MAX_DEPTH:
            return "[TRUNCATED]"
        if isinstance(value, str | int):
            return _redact_scalar(value)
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
