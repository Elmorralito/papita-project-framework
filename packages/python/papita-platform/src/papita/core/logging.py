"""Structured logging with secret redaction and request context."""

from __future__ import annotations

import json
import logging
import re
import sys
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from papita.core import context

REDACTED = "[REDACTED]"

RedactionRule = tuple[re.Pattern[str], str]

DEFAULT_REDACTION_RULES: tuple[RedactionRule, ...] = (
    # Bearer / Basic authorization values
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), rf"\1 {REDACTED}"),
    # JWT-shaped tokens
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\b"), REDACTED),
    # Password inside a DSN: scheme://user:password@host
    (re.compile(r"(://[^:/@\s]+):[^@\s]+@"), rf"\1:{REDACTED}@"),
    # key=value / "key": "value" for secret-like keys
    (
        re.compile(
            r"(?i)([\"']?(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|"
            r"client[_-]?secret|authorization)[\"']?\s*[:=]\s*[\"']?)[^\s\"',}]+"
        ),
        rf"\1{REDACTED}",
    ),
    # Prefixed API tokens: <prefix>_<urlsafe 32+>
    (re.compile(r"\b[a-z]{2,6}_[A-Za-z0-9_-]{32,}\b"), REDACTED),
)


def redact(text: str, rules: Iterable[RedactionRule] = DEFAULT_REDACTION_RULES) -> str:
    """Return ``text`` with every secret-looking fragment replaced."""
    for pattern, replacement in rules:
        text = pattern.sub(replacement, text)
    return text


class RedactingFilter(logging.Filter):
    """Redacts secrets from the rendered message (args are folded into the message)."""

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
        return True


class ContextFilter(logging.Filter):
    """Adds correlation/tenant/principal ids to every record."""

    def filter(self, record: logging.LogRecord) -> bool:
        for key, value in context.snapshot().items():
            if key == "idempotency_key":
                continue
            setattr(record, key, value)
        return True


_RESERVED = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    """One JSON object per line; safe for stdout log collection."""

    def __init__(self, *, service: str, environment: str) -> None:
        super().__init__()
        self._static = {"service": service, "environment": environment}

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
            **self._static,
        }
        for key, value in vars(record).items():
            if key not in _RESERVED and not key.startswith("_") and value is not None:
                payload[key] = value
        if record.exc_info:
            payload["exc_type"] = record.exc_info[0].__name__ if record.exc_info[0] else None
            payload["exc"] = redact(self.formatException(record.exc_info))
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
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(ContextFilter())
    handler.addFilter(RedactingFilter(extra_rules))
    if json_output:
        handler.setFormatter(JsonFormatter(service=service, environment=environment))
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s [%(correlation_id)s] %(message)s")
        )
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
