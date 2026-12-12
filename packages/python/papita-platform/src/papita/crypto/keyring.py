"""Purpose-bound symmetric encryption for secrets at rest.

Fernet keys (AES-128-CBC + HMAC-SHA256) are derived from configured secrets with
HKDF-SHA256. ``info`` names the purpose (for example ``b"papita:oauth-refresh-token:v1"``),
so the same secret never yields the same key for two uses. The first secret encrypts;
later ones only decrypt, which lets a deployment rotate keys and re-encrypt rows with
:meth:`KeyRing.rotate` at its own pace.
"""

from __future__ import annotations

import base64
from collections.abc import Sequence
from datetime import timedelta

from pydantic import SecretStr

from papita.core._optional import require
from papita.core.settings import require_secret

require("cryptography", extra="crypto")

from cryptography.fernet import Fernet, InvalidToken, MultiFernet  # noqa: E402 - after the extra check
from cryptography.hazmat.primitives import hashes  # noqa: E402
from cryptography.hazmat.primitives.kdf.hkdf import HKDF  # noqa: E402

MIN_SECRET_LENGTH = 32
MAX_TOKEN_LENGTH = 1_048_576
_MIN_INFO_LENGTH = 4
_MAX_INFO_LENGTH = 255


class DecryptionError(Exception):
    """The ciphertext is invalid, was tampered with, expired, or used another key."""

    def __init__(self) -> None:
        super().__init__("The ciphertext could not be decrypted.")


class KeyRing:
    """Encrypt with the primary key; decrypt with any configured key."""

    def __init__(self, fernets: Sequence[Fernet]) -> None:
        if not fernets:
            raise ValueError("a KeyRing needs at least one key")
        self._count = len(fernets)
        self._fernet = MultiFernet(list(fernets))

    @classmethod
    def from_secrets(
        cls,
        primary: SecretStr | str,
        *previous: SecretStr | str,
        info: bytes,
        salt: bytes | None = None,
    ) -> KeyRing:
        """Derive a key ring from ``primary`` (encrypts) and ``previous`` (decrypt only).

        Each secret must pass ``require_secret`` (at least 32 characters, not a placeholder,
        enough distinct characters). ``info`` must be specific to one purpose; ``salt`` is
        optional and, when used, must stay the same for the lifetime of the data.
        """
        if not isinstance(info, bytes) or not _MIN_INFO_LENGTH <= len(info) <= _MAX_INFO_LENGTH:
            raise ValueError("info must be 4-255 bytes naming one purpose, e.g. b'papita:<purpose>:v1'")
        if salt is not None and not isinstance(salt, bytes):
            raise TypeError("salt must be bytes or None")
        raw: list[str] = []
        for index, value in enumerate((primary, *previous)):
            name = "primary" if index == 0 else f"previous[{index - 1}]"
            raw.append(require_secret(value, name=name, min_length=MIN_SECRET_LENGTH).get_secret_value())
        if len(set(raw)) != len(raw):
            raise ValueError("primary and previous secrets must all be different")
        return cls([_derive(secret, info=info, salt=salt) for secret in raw])

    def __repr__(self) -> str:
        return f"KeyRing(keys={self._count})"

    def encrypt(self, data: bytes | str) -> str:
        """Encrypt ``data`` (``str`` is UTF-8 encoded) with the primary key."""
        if isinstance(data, str):
            data = data.encode("utf-8")
        if not isinstance(data, bytes):
            raise TypeError("data must be bytes or str")
        return self._fernet.encrypt(data).decode("ascii")

    def decrypt(self, token: str | bytes, ttl: int | timedelta | None = None) -> bytes:
        """Decrypt ``token``; with ``ttl``, reject tokens older than that many seconds."""
        seconds = int(ttl.total_seconds()) if isinstance(ttl, timedelta) else ttl
        if seconds is not None and seconds <= 0:
            raise ValueError("ttl must be positive")
        try:
            return self._fernet.decrypt(_token_bytes(token), ttl=seconds)
        except InvalidToken:
            raise DecryptionError() from None

    def decrypt_text(self, token: str | bytes, ttl: int | timedelta | None = None) -> str:
        """:meth:`decrypt` and decode the plaintext as UTF-8."""
        try:
            return self.decrypt(token, ttl).decode("utf-8")
        except UnicodeDecodeError:
            raise DecryptionError() from None

    def rotate(self, token: str | bytes) -> str:
        """Re-encrypt ``token`` under the primary key, keeping its original timestamp."""
        try:
            return self._fernet.rotate(_token_bytes(token)).decode("ascii")
        except InvalidToken:
            raise DecryptionError() from None


def _derive(secret: str, *, info: bytes, salt: bytes | None) -> Fernet:
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=info).derive(secret.encode("utf-8"))
    return Fernet(base64.urlsafe_b64encode(key))


def _token_bytes(token: str | bytes) -> bytes:
    if isinstance(token, str):
        try:
            token = token.encode("ascii")
        except UnicodeEncodeError:
            raise DecryptionError() from None
    if not isinstance(token, bytes) or not token or len(token) > MAX_TOKEN_LENGTH:
        raise DecryptionError()
    return token
