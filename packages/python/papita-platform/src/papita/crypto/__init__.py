"""Encryption of secrets at rest (extra ``crypto``)."""

from papita.core._optional import require

require("cryptography", extra="crypto")

from papita.crypto.keyring import DecryptionError, KeyRing  # noqa: E402

__all__ = ["DecryptionError", "KeyRing"]
