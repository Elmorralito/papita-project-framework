"""Dead-letter records and payload redaction for failed ingestion items.

Dead letters are written for items that can never succeed as-is (parse or
validation failures). Their payloads are always passed through
:func:`redact_payload` first so a dead-letter store never becomes a second copy of
sensitive input.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import threading
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from papita.core.logging import OPAQUE_TOKEN_RULES, PROVIDER_TOKEN_RULES, REDACTED, redact

DEFAULT_MAX_TEXT_CHARS = 1024
"""Payloads longer than this (after redaction) are reduced to a hash + length."""

CARD_PLACEHOLDER = "[REDACTED_CARD]"
TOKEN_PLACEHOLDER = REDACTED

_STRIP_CHARS = re.compile(
    # C0 controls except TAB/LF/CR, DEL, C1 controls, soft hyphen
    "[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u00ad"
    # Mongolian vowel separator, zero-width, bidi marks/embeddings/overrides/isolates,
    # line/paragraph separators, BOM
    "\u061c\u180e\u200b-\u200f\u2028\u2029\u202a-\u202e\u2060-\u2069\ufeff]"
)
_NON_ASCII_DIGIT = re.compile(r"(?![0-9])\d")
_CARD_PUNCTUATION = r"\-\u2010-\u2015\u2212./_"
_CARD_GAP = rf"(?:\s{{0,3}}[{_CARD_PUNCTUATION}]\s{{0,3}}|\s{{1,3}})"
_CARD_CANDIDATE = re.compile(rf"(?<![0-9])[0-9](?:{_CARD_GAP}?[0-9]){{12,}}(?![0-9])")
_DIGIT_GROUP = re.compile(r"[0-9]+")
_CARD_MIN_DIGITS = 13
_CARD_MAX_DIGITS = 19
_CARD_TAIL_MAX_DIGITS = 7
_CARD_LEADING_DIGITS = frozenset("23456")
MIN_DIGEST_KEY_BYTES = 16
"""Minimum length of the HMAC key that enables ``payload_sha256`` digests."""
_EXTRA_TOKEN_RULES = (*PROVIDER_TOKEN_RULES, *OPAQUE_TOKEN_RULES)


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


def is_card_number(digits: str) -> bool:
    """Return True when ``digits`` is entirely a 13-19 digit, Luhn-valid ASCII number."""
    return digits.isascii() and _CARD_MIN_DIGITS <= len(digits) <= _CARD_MAX_DIGITS and luhn_valid(digits)


def is_plausible_card_number(digits: str) -> bool:
    """Return True when ``digits`` is a card number (see :func:`is_card_number`) with a card-network prefix.

    The leading digit must be 2-6 (Mastercard 2/5, Amex/JCB/Diners 3, Visa 4,
    Discover/UnionPay 6), so epoch milliseconds and most snowflake ids that happen to
    pass Luhn are not taken for cards.
    """
    return is_card_number(digits) and digits[0] in _CARD_LEADING_DIGITS


type _LuhnSums = tuple[tuple[list[int], list[int]], tuple[list[int], list[int]]]


def _luhn_sums(digits: str) -> _LuhnSums:
    """Prefix sums ``(plain, doubled)``; ``plain[p][k]`` sums digits at indexes < k with parity p."""
    length = len(digits)
    plain = ([0] * (length + 1), [0] * (length + 1))
    doubled = ([0] * (length + 1), [0] * (length + 1))
    for index, char in enumerate(digits):
        value = ord(char) - 48
        twice = value * 2 - 9 if value > 4 else value * 2
        for parity in (0, 1):
            hit = index % 2 == parity
            plain[parity][index + 1] = plain[parity][index] + (value if hit else 0)
            doubled[parity][index + 1] = doubled[parity][index] + (twice if hit else 0)
    return plain, doubled


def _luhn_window_valid(sums: _LuhnSums, start: int, end: int) -> bool:
    plain, doubled = sums
    keep = (end - 1) % 2
    total = plain[keep][end] - plain[keep][start] + doubled[1 - keep][end] - doubled[1 - keep][start]
    return total % 10 == 0


def contains_luhn_window(digits: str) -> bool:
    """Return True when any 13-19 digit window of ``digits`` passes the Luhn check.

    Runs in linear time (prefix sums per digit parity), so arbitrarily long digit runs
    cannot be used to slow redaction down.

    Args:
        digits: ASCII digits only.

    Returns:
        Whether some contiguous window of 13 to 19 digits is Luhn-valid.
    """
    if not digits.isascii() or not digits.isdigit():
        return False
    sums = _luhn_sums(digits)
    for end in range(_CARD_MIN_DIGITS, len(digits) + 1):
        for size in range(_CARD_MIN_DIGITS, min(_CARD_MAX_DIGITS, end) + 1):
            if _luhn_window_valid(sums, end - size, end):
                return True
    return False


def _merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _is_glued(text: str, start: int, end: int) -> bool:
    return (start > 0 and text[start - 1].isalpha()) or (end < len(text) and text[end].isalpha())


def _whole_card_spans(text: str, run: re.Match[str]) -> list[tuple[int, int]]:
    """Spans of whole digit groups in ``run`` forming a plausible card, each with its short tail.

    Every group starts at most 19 candidate spans, each checked in constant time, so
    the scan is linear in the run length.
    """
    groups = [(group.start(), group.end()) for group in _DIGIT_GROUP.finditer(text, run.start(), run.end())]
    digits = "".join(text[start:end] for start, end in groups)
    offsets = [0]
    for start, end in groups:
        offsets.append(offsets[-1] + end - start)
    sums = _luhn_sums(digits)
    spans: list[tuple[int, int]] = []
    for first, (start, _) in enumerate(groups):
        if digits[offsets[first]] not in _CARD_LEADING_DIGITS:
            continue
        for last in range(first, len(groups)):
            size = offsets[last + 1] - offsets[first]
            if size > _CARD_MAX_DIGITS:
                break
            if size < _CARD_MIN_DIGITS or _is_glued(text, start, groups[last][1]):
                continue
            if not _luhn_window_valid(sums, offsets[first], offsets[last + 1]):
                continue
            tail_end = last
            while (
                tail_end + 1 < len(groups)
                and offsets[tail_end + 2] - offsets[last + 1] <= _CARD_TAIL_MAX_DIGITS
            ):
                tail_end += 1
            spans.append((start, groups[tail_end][1]))
    return _merge_spans(spans)


def _card_spans(text: str, *, whole_run: bool) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for run in _CARD_CANDIDATE.finditer(text):
        if whole_run:
            spans.extend(_whole_card_spans(text, run))
        elif contains_luhn_window("".join(_DIGIT_GROUP.findall(run.group(0)))):
            spans.append(run.span())
    return spans


def _replace_spans(text: str, spans: list[tuple[int, int]]) -> str:
    pieces: list[str] = []
    cursor = 0
    for start, end in spans:
        pieces += (text[cursor:start], CARD_PLACEHOLDER)
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces)


def _normalize(text: str) -> str:
    cleaned = unicodedata.normalize("NFKC", _STRIP_CHARS.sub("", text))
    cleaned = _NON_ASCII_DIGIT.sub(lambda m: str(unicodedata.digit(m.group(0))), cleaned)
    return _STRIP_CHARS.sub("", cleaned)


def _normalize_with_origins(text: str) -> tuple[str, list[int] | None]:
    """Per-character :func:`_normalize`, with the index in ``text`` each output character came from.

    The origin list is ``None`` when normalisation changes nothing.
    """
    if text.isascii() and _STRIP_CHARS.search(text) is None:
        return text, None
    chars: list[str] = []
    origins: list[int] = []
    for index, char in enumerate(text):
        for piece in _normalize(char):
            chars.append(piece)
            origins.append(index)
    return "".join(chars), origins


def mask_card_numbers(text: str, *, whole_run: bool = False) -> str:
    """Mask card numbers in runs of digits.

    A run is 13 or more digits in groups separated by one ``-``, ``.``, ``/``, ``_`` (or
    Unicode dash) with up to three whitespace characters on each side, or by one to three
    whitespace characters alone. By default a run is masked when any 13-19 digit window
    passes the Luhn check, and the whole run is replaced so trailing digits such as an
    expiry date or CVV cannot keep the card number visible. With ``whole_run=True`` only
    a span of whole digit groups that forms a plausible card number (see
    :func:`is_plausible_card_number`) and is not glued to a letter is masked, together
    with following groups totalling at most 7 digits (expiry/CVV); digits before the
    card (a date, a phone number) stay visible, and so do long identifiers that merely
    contain a Luhn window and digit runs inside hex digests or other alphanumeric
    identifiers.

    Matching runs on a normalised copy (see :func:`redact_text`), but only the matched
    characters of ``text`` are replaced; the rest of ``text`` is returned unchanged.

    Args:
        text: Text to scan.
        whole_run: Use the whole-group rule instead of the any-window rule.

    Returns:
        ``text`` with card-like spans replaced by :data:`CARD_PLACEHOLDER`.
    """
    normalized, origins = _normalize_with_origins(text)
    spans = _card_spans(normalized, whole_run=whole_run)
    if origins is not None:
        spans = _merge_spans([(origins[start], origins[end - 1] + 1) for start, end in spans])
    return _replace_spans(text, spans)


def redact_text(text: str) -> str:
    """Normalise ``text`` and mask card numbers and token-like strings.

    The text is NFKC-normalised (fullwidth digits become ASCII), other Unicode decimal
    digits are mapped to ASCII, and control, bidi, zero-width and invisible separator
    characters are stripped before matching. Card numbers are runs of 13 or more digits
    (see :func:`mask_card_numbers` for the separators allowed) containing a 13-19 digit
    window that passes the Luhn check; the whole run is masked. Tokens include
    bearer/basic credentials, JWTs, ``key=value`` secrets, provider credential shapes and
    long opaque API-token-looking strings.

    Args:
        text: Untrusted text.

    Returns:
        The normalised, redacted text.
    """
    normalized = _normalize(text)
    cleaned = _replace_spans(normalized, _card_spans(normalized, whole_run=False))
    cleaned = redact(cleaned)
    for pattern, replacement in _EXTRA_TOKEN_RULES:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def validate_digest_key(key: bytes | None) -> None:
    """Check a dead-letter digest key.

    Args:
        key: ``None`` (digests disabled) or a deployment secret.

    Raises:
        TypeError: ``key`` is not bytes.
        ValueError: ``key`` is shorter than :data:`MIN_DIGEST_KEY_BYTES`.
    """
    if key is None:
        return
    if not isinstance(key, bytes):
        raise TypeError("digest_key must be bytes")
    if len(key) < MIN_DIGEST_KEY_BYTES:
        raise ValueError(f"digest_key must be at least {MIN_DIGEST_KEY_BYTES} bytes")


def payload_digest(payload: str | bytes, *, digest_key: bytes | None = None) -> tuple[str | None, int]:
    """Keyed digest and byte length of the raw payload.

    A plain hash of a short or low-entropy payload (a card number, a one-time code) can
    be brute-forced, so the digest is an HMAC-SHA256 keyed with a deployment secret and
    is omitted entirely when no key is configured.

    Args:
        payload: Raw payload.
        digest_key: Deployment secret of at least :data:`MIN_DIGEST_KEY_BYTES` bytes;
            ``None`` disables the digest.

    Returns:
        ``(hex_digest_or_None, byte_length)``.

    Raises:
        TypeError: ``digest_key`` is not bytes.
        ValueError: ``digest_key`` is too short.
    """
    validate_digest_key(digest_key)
    raw = payload.encode("utf-8", "surrogatepass") if isinstance(payload, str) else payload
    if digest_key is None:
        return None, len(raw)
    return hmac.new(digest_key, raw, hashlib.sha256).hexdigest(), len(raw)


def redact_payload(
    payload: str | bytes,
    *,
    max_chars: int = DEFAULT_MAX_TEXT_CHARS,
    digest_key: bytes | None = None,
) -> str:
    """Return a storage-safe representation of ``payload``.

    Short text is returned with :func:`redact_text` applied. Long free text and
    binary (non UTF-8) payloads are reduced to :func:`summarize_payload` of the
    original payload, so items can still be correlated without storing content.

    Args:
        payload: Raw payload.
        max_chars: Longest redacted text kept inline.
        digest_key: Optional HMAC key; see :func:`payload_digest`.

    Returns:
        Redacted text or a summary marker.

    Raises:
        ValueError: ``max_chars`` is not positive or ``digest_key`` is too short.
    """
    if max_chars < 1:
        raise ValueError("max_chars must be positive")
    validate_digest_key(digest_key)
    if isinstance(payload, bytes):
        try:
            text = payload.decode("utf-8")
        except UnicodeDecodeError:
            return summarize_payload(payload, digest_key=digest_key)
    else:
        text = payload
    redacted = redact_text(text)
    if len(redacted) > max_chars:
        return summarize_payload(payload, digest_key=digest_key)
    return redacted


def summarize_payload(payload: str | bytes, *, digest_key: bytes | None = None) -> str:
    """Marker for a payload that must not be stored.

    Args:
        payload: Raw payload.
        digest_key: Optional HMAC key; see :func:`payload_digest`.

    Returns:
        ``"[hmac-sha256:<hex> length:<bytes>]"`` with a key, otherwise
        ``"[redacted length:<bytes>]"``.
    """
    digest, length = payload_digest(payload, digest_key=digest_key)
    if digest is None:
        return f"[redacted length:{length}]"
    return f"[hmac-sha256:{digest} length:{length}]"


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

    ``payload`` is already redacted; ``payload_sha256`` (an HMAC-SHA256 keyed with the
    deployment ``digest_key``, ``None`` when no key was given) and ``payload_length``
    describe the original payload for correlation and deduplication.
    """

    ref: str
    stage: ErrorStage
    error_type: str
    payload: str
    payload_sha256: str | None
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
        digest_key: bytes | None = None,
    ) -> DeadLetter:
        """Create a dead letter, redacting the payload and metadata values.

        Args:
            ref: Item reference (redacted and bounded).
            stage: Failing pipeline stage.
            error: The failure; only its type is kept.
            payload: Raw payload (redacted or summarised).
            source: Source label.
            content_type: Payload content type.
            metadata: String metadata (keys and values redacted).
            max_chars: Longest redacted payload kept inline.
            digest_key: Deployment secret (>= :data:`MIN_DIGEST_KEY_BYTES` bytes) for the
                keyed ``payload_sha256``; without it no digest is stored.

        Returns:
            The redacted dead letter.
        """
        digest, length = payload_digest(payload, digest_key=digest_key)
        return cls(
            ref=redact_text(ref)[:256],
            stage=stage,
            error_type=type(error).__name__,
            payload=redact_payload(payload, max_chars=max_chars, digest_key=digest_key),
            payload_sha256=digest,
            payload_length=length,
            source=source,
            content_type=content_type,
            metadata={
                redact_text(k)[:64]: redact_payload(v, max_chars=256, digest_key=digest_key)
                for k, v in (metadata or {}).items()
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
