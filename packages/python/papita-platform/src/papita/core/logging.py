"""Structured logging with secret redaction and request context."""

from __future__ import annotations

import json
import logging
import re
import sys
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from itertools import islice
from typing import Any

from papita.core import context

REDACTED = "[REDACTED]"

RedactionRule = tuple[re.Pattern[str], str | Callable[[re.Match[str]], str]]
"""``(pattern, replacement)`` applied with ``pattern.sub``; the replacement may be a function."""

_USER_END = re.compile(r"[:/@]")
_AUTHORITY_END = re.compile(r"[/?#]")


def _mask_url_passwords(match: re.Match[str]) -> str:
    """Mask the password of every ``://[user]:password@host`` inside one URL-like token.

    The password may contain ``@`` and ``/``, so it runs to the last ``@`` of the first
    ``/?#``-delimited segment after the ``:`` that holds one (over-masking beats leaking).
    Every scan resumes past the previous one, so the work is linear in the token length.
    """
    token = match.group(0)
    parts: list[str] = []
    emitted = 0
    start = 0
    next_at = token.find("@")
    while start >= 0 and next_at >= 0:
        user_end = _USER_END.search(token, start + 3)
        if user_end is None:
            break
        if user_end.group() != ":":
            start = token.find("://", user_end.start())
            continue
        colon = user_end.start()
        if next_at < colon:
            next_at = token.find("@", colon)
            if next_at < 0:
                break
        segment_end = _AUTHORITY_END.search(token, next_at)
        last_at = token.rfind("@", next_at, segment_end.start() if segment_end else len(token))
        if last_at > colon + 1:
            parts += (token[emitted : colon + 1], REDACTED)
            emitted = last_at
        start = token.find("://", last_at)
        next_at = token.find("@", last_at + 1)
    return "".join(parts) + token[emitted:]


_SENSITIVE_NAME = (
    r"[\"']?(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|"
    r"client[_-]?secret|authorization)[\"']?\s*[:=]\s*"
)

DEFAULT_REDACTION_RULES: tuple[RedactionRule, ...] = (
    # Bearer / Basic authorization values
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), rf"\1 {REDACTED}"),
    # JWT-shaped tokens
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\b"), REDACTED),
    # Password inside a DSN: scheme://[user]:password@host. Quotes end the token so it cannot
    # span JSON or repr fields.
    (re.compile(r"://[^\s\"']+"), _mask_url_passwords),
    # Quoted values of secret-like keys, which may contain whitespace
    (
        re.compile(rf"(?i)({_SENSITIVE_NAME})([\"'])(?:\\.|(?!\2)[^\\\n]){{1,1024}}\2"),
        rf"\1\2{REDACTED}\2",
    ),
    # key=value / "key": "value" for secret-like keys
    (re.compile(rf"(?i)({_SENSITIVE_NAME}[\"']?)[^\s\"',}}]+"), rf"\1{REDACTED}"),
    # Prefixed API tokens: <prefix>_<urlsafe 32+>
    (re.compile(r"\b[a-z]{2,6}_[A-Za-z0-9_-]{32,}\b"), REDACTED),
)

PROVIDER_TOKEN_RULES: tuple[RedactionRule, ...] = (
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"), REDACTED),
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"), REDACTED),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), REDACTED),
    (re.compile(r"\b(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{24,}"), REDACTED),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}"), REDACTED),
    (re.compile(r"\bglpat-[0-9A-Za-z_-]{20,}"), REDACTED),
)
"""Well-known provider credential shapes (``sk-`` API keys, ``xox?-`` chat tokens, cloud access key ids,
``sk_live_``/``rk_live_``/``sk_test_`` payment keys, ``AIza`` cloud API keys, ``glpat-`` access tokens).

Not part of :data:`DEFAULT_REDACTION_RULES`; callers opt in."""

OPAQUE_TOKEN_RULES: tuple[RedactionRule, ...] = (
    (
        re.compile(r"(?<![A-Za-z0-9_-])(?=[A-Za-z0-9_-]*[0-9])(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{32,}"),
        REDACTED,
    ),
)
"""Long opaque strings mixing letters and digits (session ids, API keys, hashes).

Aggressive: it also masks digests, identifiers and pagination cursors, so it suits stores
that must never hold secrets (dead letters) rather than output that callers act on."""


def redact(text: str, rules: Iterable[RedactionRule] = DEFAULT_REDACTION_RULES) -> str:
    """Return ``text`` with every secret-looking fragment replaced."""
    for pattern, replacement in rules:
        text = pattern.sub(replacement, text)
    return text


_RESERVED = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}

_SENSITIVE_KEY = re.compile(rf"(?i)(?:{_SENSITIVE_NAME})$")
_SENSITIVE_KEY_NAMES = frozenset({"cookie", "set-cookie", "proxy-authorization"})
_MAX_EXTRA_DEPTH = 8
_MAX_EXTRA_ITEMS = 256
_TRUNCATED = "[TRUNCATED]"


def _extra_items(record: logging.LogRecord) -> list[tuple[str, Any]]:
    return [(k, v) for k, v in vars(record).items() if k not in _RESERVED and not k.startswith("_")]


def _sensitive_key(key: object) -> bool:
    """Whether ``key`` names a secret: a session header, or the rule that masks ``key=value`` text."""
    name = str(key)[-256:]
    return (
        name.lower().replace("_", "-") in _SENSITIVE_KEY_NAMES
        or _SENSITIVE_KEY.search(f"{name}=") is not None
    )


def _redact_value(
    value: Any, rules: Iterable[RedactionRule], *, stringify: bool = False, depth: int = 0
) -> Any:
    """Copy of ``value`` with string leaves redacted and values under secret-like keys masked.

    Containers deeper than :data:`_MAX_EXTRA_DEPTH` or longer than :data:`_MAX_EXTRA_ITEMS`
    are truncated. Other objects pass through unless ``stringify`` renders them as redacted
    text (for output that would otherwise ``str()`` them unredacted).
    """
    if isinstance(value, str):
        return redact(value, rules)
    if value is None or isinstance(value, bool | int | float):
        return value
    if not isinstance(value, Mapping | list | tuple | set | frozenset):
        return redact(str(value), rules) if stringify else value
    if depth >= _MAX_EXTRA_DEPTH:
        return _TRUNCATED
    if isinstance(value, Mapping):
        pairs = list(islice(value.items(), _MAX_EXTRA_ITEMS + 1))
        result: dict[Any, Any] = {}
        for key, item in pairs[:_MAX_EXTRA_ITEMS]:
            out_key = key if not stringify or key is None or isinstance(key, str | int | float) else str(key)
            if _sensitive_key(key) and item is not None:
                result[out_key] = REDACTED
            else:
                result[out_key] = _redact_value(item, rules, stringify=stringify, depth=depth + 1)
        if len(pairs) > _MAX_EXTRA_ITEMS:
            result[_TRUNCATED] = f"more than {_MAX_EXTRA_ITEMS} items"
        return result
    items = list(islice(value, _MAX_EXTRA_ITEMS + 1))
    redacted = [
        _redact_value(item, rules, stringify=stringify, depth=depth + 1) for item in items[:_MAX_EXTRA_ITEMS]
    ]
    if len(items) > _MAX_EXTRA_ITEMS:
        redacted.append(_TRUNCATED)
    return redacted


def _redact_extra(key: str, value: Any, rules: Iterable[RedactionRule], *, stringify: bool = False) -> Any:
    if _sensitive_key(key) and value is not None:
        return REDACTED
    return _redact_value(value, rules, stringify=stringify)


class RedactingFilter(logging.Filter):
    """Redacts secrets from the rendered message and from ``extra=`` values.

    Args are folded into the message first, so secrets passed as ``%s`` arguments are
    covered too. Extras whose name looks secret are masked; string extras are redacted, and
    dict/list extras are copied with the same treatment applied recursively (bounded).
    """

    def __init__(self, extra_rules: Iterable[RedactionRule] = ()) -> None:
        super().__init__()
        self._patterns = (*DEFAULT_REDACTION_RULES, *extra_rules)

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except (TypeError, ValueError):
            message = str(record.msg)
        record.msg = redact(message, self._patterns)
        record.args = None
        for key, value in _extra_items(record):
            setattr(record, key, _redact_extra(key, value, self._patterns))
        return True


class RedactingFormatter(logging.Formatter):
    """Plain-text formatter that also redacts tracebacks and stack info."""

    def __init__(self, fmt: str | None = None, *, extra_rules: Iterable[RedactionRule] = ()) -> None:
        super().__init__(fmt)
        self._patterns = (*DEFAULT_REDACTION_RULES, *extra_rules)

    def formatException(self, ei: Any) -> str:  # noqa: N802 - logging.Formatter API
        """Render the exception, then redact it (the result is cached on the record)."""
        return redact(super().formatException(ei), self._patterns)

    def formatStack(self, stack_info: str) -> str:  # noqa: N802 - logging.Formatter API
        """Render ``stack_info`` with secrets redacted."""
        return redact(super().formatStack(stack_info), self._patterns)


class ContextFilter(logging.Filter):
    """Adds correlation/tenant/principal ids to every record."""

    def filter(self, record: logging.LogRecord) -> bool:
        for key, value in context.snapshot().items():
            if key == "idempotency_key":
                continue
            setattr(record, key, value)
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line; safe for stdout log collection.

    Extras and the traceback are redacted with the default rules plus ``extra_rules``.
    """

    def __init__(self, *, service: str, environment: str, extra_rules: Iterable[RedactionRule] = ()) -> None:
        super().__init__()
        self._static = {"service": service, "environment": environment}
        self._patterns = (*DEFAULT_REDACTION_RULES, *extra_rules)

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
            **self._static,
        }
        for key, value in _extra_items(record):
            if value is not None:
                payload[key] = _redact_extra(key, value, self._patterns, stringify=True)
        if record.exc_info:
            payload["exc_type"] = record.exc_info[0].__name__ if record.exc_info[0] else None
            payload["exc"] = redact(self.formatException(record.exc_info), self._patterns)
        return json.dumps(payload, default=str, separators=(",", ":"))


def configure_logging(
    *,
    service: str,
    environment: str,
    level: str = "INFO",
    json_output: bool = True,
    extra_rules: Iterable[RedactionRule] = (),
) -> None:
    """Configure the root logger once: JSON to stdout with redaction and context."""
    extra_rules = tuple(extra_rules)
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(ContextFilter())
    handler.addFilter(RedactingFilter(extra_rules))
    if json_output:
        handler.setFormatter(JsonFormatter(service=service, environment=environment, extra_rules=extra_rules))
    else:
        handler.setFormatter(
            RedactingFormatter(
                "%(asctime)s %(levelname)s %(name)s [%(correlation_id)s] %(message)s", extra_rules=extra_rules
            )
        )
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
