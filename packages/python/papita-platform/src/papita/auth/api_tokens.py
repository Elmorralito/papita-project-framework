"""Personal API access tokens.

A token is ``<prefix><random>`` where ``prefix`` is 2-6 lowercase letters plus ``_``
(for example ``pat_``). That shape matches the redaction rule in
:mod:`papita.core.logging`, so a token that slips into a log line is masked.

The plaintext exists only in the :class:`GeneratedToken` returned by :func:`generate`;
persist ``token_hash`` (SHA-256 hex) and the non-secret ``prefix`` used for display and
lookup. A SHA-256 digest is sufficient here because the secret carries 256 bits of
randomness, so it cannot be brute-forced the way a password can.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass, field

PREFIX_PATTERN = re.compile(r"^[a-z]{2,6}_$")
_HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_RANDOM_BYTES = 32
_VISIBLE_RANDOM_CHARS = 8
_MAX_TOKEN_LENGTH = 256
_DUMMY_HASH = hashlib.sha256(b"papita:api-token:dummy").hexdigest()


@dataclass(frozen=True, slots=True)
class GeneratedToken:
    """A freshly minted token. Show ``plaintext`` to the user once, then discard it."""

    plaintext: str = field(repr=False)
    prefix: str
    token_hash: str


def validate_prefix(prefix: str) -> str:
    """Return ``prefix`` if it is 2-6 lowercase letters followed by ``_``."""
    if not PREFIX_PATTERN.fullmatch(prefix):
        raise ValueError("token prefix must be 2-6 lowercase letters followed by '_', e.g. 'pat_'")
    return prefix


def hash_token(plaintext: str) -> str:
    """SHA-256 hex digest of the full token, prefix included."""
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def visible_prefix(plaintext: str) -> str:
    """Non-secret identifier shown in listings: the type prefix plus 8 random characters."""
    head, sep, body = plaintext.partition("_")
    if not sep:
        raise ValueError("not an API token")
    return f"{head}_{body[:_VISIBLE_RANDOM_CHARS]}"


def generate(prefix: str) -> GeneratedToken:
    """Mint a token with 256 bits of randomness under ``prefix``."""
    validate_prefix(prefix)
    plaintext = prefix + secrets.token_urlsafe(_RANDOM_BYTES)
    return GeneratedToken(
        plaintext=plaintext, prefix=visible_prefix(plaintext), token_hash=hash_token(plaintext)
    )


def looks_like_token(value: str, prefix: str) -> bool:
    """Cheap shape check used to route a bearer value to API-token verification."""
    validate_prefix(prefix)
    return value.startswith(prefix) and len(prefix) + 32 <= len(value) <= _MAX_TOKEN_LENGTH


def verify(presented: str | None, stored_hash: str | None) -> bool:
    """Constant-time check of ``presented`` against ``stored_hash``.

    When no row was found (``stored_hash`` is ``None``) or it is malformed, the comparison
    still runs against a dummy digest so the timing does not reveal whether the token
    exists.
    """
    candidate = presented if presented is not None and len(presented) <= _MAX_TOKEN_LENGTH else ""
    usable = stored_hash is not None and _HASH_PATTERN.fullmatch(stored_hash) is not None
    expected = stored_hash if usable and stored_hash is not None else _DUMMY_HASH
    matches = hmac.compare_digest(expected, hash_token(candidate))
    return matches and usable and bool(candidate)
