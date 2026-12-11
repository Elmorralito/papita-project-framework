"""Dead-letter records and payload redaction for failed ingestion items.

Dead letters are written for items that can never succeed as-is (parse or
validation failures). Their payloads are always passed through
:func:`redact_payload` first so a dead-letter store never becomes a second copy of
sensitive input.
"""

from __future__ import annotations

import hashlib
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from papita.core.logging import REDACTED, redact

DEFAULT_MAX_TEXT_CHARS = 1024
"""Payloads longer than this (after redaction) are reduced to a hash + length."""

CARD_PLACEHOLDER = "[REDACTED_CARD]"
TOKEN_PLACEHOLDER = REDACTED

_STRIP_CHARS = re.compile(
    # C0 controls except TAB/LF/CR, DEL, C1 controls
    "[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f"
    # zero-width, bidi marks/embeddings/overrides/isolates, BOM
    "\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]"
)
_CARD_CANDIDATE = re.compile(r"(?<![0-9])(?:[0-9][ -]?){12,18}[0-9](?![0-9])")
_EXTRA_TOKEN_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"), TOKEN_PLACEHOLDER),
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"), TOKEN_PLACEHOLDER),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), TOKEN_PLACEHOLDER),
    # Long opaque tokens mixing letters and digits (session ids, API keys, hashes)
    (
        re.compile(r"(?<![A-Za-z0-9_-])(?=[A-Za-z0-9_-]*[0-9])(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{32,}"),
        TOKEN_PLACEHOLDER,
    ),
)


def luhn_valid(digits: str) -> bool:
    """Return True when ``digits`` (only 0-9) passes the Luhn checksum."""
    if not digits.isdigit():
        return False
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = ord(char) - 48
        if index % 2 == 1:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def _mask_card(match: re.Match[str]) -> str:
    digits = re.sub(r"[ -]", "", match.group(0))
    if 13 <= len(digits) <= 19 and luhn_valid(digits):
        return CARD_PLACEHOLDER
    return match.group(0)


def redact_text(text: str) -> str:
    """Strip control/bidi characters and mask card numbers and token-like strings.

    Card numbers are 13-19 digit runs (optionally separated by single spaces or
    dashes) that pass the Luhn check. Tokens include bearer/basic credentials, JWTs,
    ``key=value`` secrets and long opaque API-token-looking strings.
    """
    cleaned = _STRIP_CHARS.sub("", text)
    cleaned = _CARD_CANDIDATE.sub(_mask_card, cleaned)
    cleaned = redact(cleaned)
    for pattern, replacement in _EXTRA_TOKEN_RULES:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def payload_digest(payload: str | bytes) -> tuple[str, int]:
    """SHA-256 hex digest and byte length of the raw payload."""
    raw = payload.encode("utf-8", "surrogatepass") if isinstance(payload, str) else payload
    return hashlib.sha256(raw).hexdigest(), len(raw)


def redact_payload(payload: str | bytes, *, max_chars: int = DEFAULT_MAX_TEXT_CHARS) -> str:
    """Return a storage-safe representation of ``payload``.

    Short text is returned with :func:`redact_text` applied. Long free text and
    binary (non UTF-8) payloads are reduced to ``"[sha256:<hex> length:<bytes>]"`` of
    the original payload, so items can still be correlated without storing content.
    """
    if max_chars < 1:
        raise ValueError("max_chars must be positive")
    if isinstance(payload, bytes):
        try:
            text = payload.decode("utf-8")
        except UnicodeDecodeError:
            return summarize_payload(payload)
    else:
        text = payload
    redacted = redact_text(text)
    if len(redacted) > max_chars:
        return summarize_payload(payload)
    return redacted


def summarize_payload(payload: str | bytes) -> str:
    """Hash + length marker for a payload that must not be stored."""
    digest, length = payload_digest(payload)
    return f"[sha256:{digest} length:{length}]"


def safe_error_message(exc: BaseException, *, max_chars: int = 200) -> str:
    """Redacted, single-line, bounded rendering of an exception message."""
    message = " ".join(redact_text(str(exc)).split())
    if len(message) > max_chars:
        message = message[: max_chars - 3] + "..."
    return message


class ErrorStage(StrEnum):
    """Pipeline stage at which an ingestion item failed."""

    FETCH = "fetch"
    PARSE = "parse"
    VALIDATION = "validation"
    PERSIST = "persist"
    ACK = "ack"


@dataclass(frozen=True, slots=True)
class DeadLetter:
    """A redacted record of an item that could not be ingested.

    ``payload`` is already redacted; ``payload_sha256``/``payload_length`` describe the
    original payload for correlation and deduplication.
    """

    ref: str
    stage: ErrorStage
    error_type: str
    payload: str
    payload_sha256: str
    payload_length: int
    source: str | None = None
    content_type: str | None = None
    metadata: Mapping[str, str] = field(default_factory=dict)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @classmethod
    def build(
        cls,
        *,
        ref: str,
        stage: ErrorStage,
        error: BaseException,
        payload: str | bytes,
        source: str | None = None,
        content_type: str | None = None,
        metadata: Mapping[str, str] | None = None,
        max_chars: int = DEFAULT_MAX_TEXT_CHARS,
    ) -> DeadLetter:
        """Create a dead letter, redacting the payload and metadata values."""
        digest, length = payload_digest(payload)
        return cls(
            ref=redact_text(ref)[:256],
            stage=stage,
            error_type=type(error).__name__,
            payload=redact_payload(payload, max_chars=max_chars),
            payload_sha256=digest,
            payload_length=length,
            source=source,
            content_type=content_type,
            metadata={
                redact_text(k)[:64]: redact_payload(v, max_chars=256) for k, v in (metadata or {}).items()
            },
        )


@runtime_checkable
class DeadLetterSink(Protocol):
    """Port for storing dead letters (database table, queue, object store...)."""

    def write(self, letter: DeadLetter) -> None:
        """Persist ``letter``; raise on failure so the item is not acknowledged."""
        ...


class InMemoryDeadLetterSink:
    """Thread-safe in-memory sink for tests and local development."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._letters: list[DeadLetter] = []

    def write(self, letter: DeadLetter) -> None:
        """Store ``letter`` in memory."""
        with self._lock:
            self._letters.append(letter)

    @property
    def letters(self) -> tuple[DeadLetter, ...]:
        """Snapshot of stored dead letters."""
        with self._lock:
            return tuple(self._letters)
