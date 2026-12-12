"""Argon2id password hashing with rehash-on-login.

Defaults follow argon2-cffi's RFC 9106 low-memory profile. Custom parameters may not go
below the ``MIN_*`` floors (the OWASP Argon2id minimum of 19 MiB and two passes, 16-byte
salt and hash). Passwords and hashes are never logged or included in exception messages.
"""

from __future__ import annotations

import contextlib
import threading

from papita.core._optional import require

require("argon2", extra="auth")

from argon2 import PasswordHasher  # noqa: E402 - imported after the extra check
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError  # noqa: E402

MAX_PASSWORD_LENGTH = 1024
MIN_TIME_COST = 2
MIN_MEMORY_COST = 19_456
MIN_HASH_LEN = 16
MIN_SALT_LEN = 16


class Argon2PasswordHasher:
    """Hash, verify and transparently upgrade Argon2id password hashes.

    ``verify`` performs a full Argon2 verification against a dummy hash whenever there is
    no usable stored hash (``password_hash=None`` for an unknown account, or an empty,
    disabled or non-Argon2 value), so response time does not reveal whether the account
    exists or can sign in with a password.

    Args:
        time_cost: Passes over memory; at least ``MIN_TIME_COST``.
        memory_cost: Memory in KiB; at least ``MIN_MEMORY_COST``.
        parallelism: Lanes.
        hash_len: Digest length in bytes; at least ``MIN_HASH_LEN``.
        salt_len: Salt length in bytes; at least ``MIN_SALT_LEN``.
        allow_weak: Skip the floors. For test suites only (cheap hashing); never set it in
            application code.

    Raises:
        ValueError: A parameter is below its floor and ``allow_weak`` is false.
    """

    def __init__(
        self,
        *,
        time_cost: int | None = None,
        memory_cost: int | None = None,
        parallelism: int | None = None,
        hash_len: int | None = None,
        salt_len: int | None = None,
        allow_weak: bool = False,
    ) -> None:
        defaults = PasswordHasher()
        params = {
            "time_cost": defaults.time_cost if time_cost is None else time_cost,
            "memory_cost": defaults.memory_cost if memory_cost is None else memory_cost,
            "parallelism": defaults.parallelism if parallelism is None else parallelism,
            "hash_len": defaults.hash_len if hash_len is None else hash_len,
            "salt_len": defaults.salt_len if salt_len is None else salt_len,
        }
        if not allow_weak:
            floors = {
                "time_cost": MIN_TIME_COST,
                "memory_cost": MIN_MEMORY_COST,
                "hash_len": MIN_HASH_LEN,
                "salt_len": MIN_SALT_LEN,
            }
            for name, floor in floors.items():
                if params[name] < floor:
                    raise ValueError(f"{name} must be at least {floor}")
        self._hasher = PasswordHasher(
            time_cost=params["time_cost"],
            memory_cost=params["memory_cost"],
            parallelism=params["parallelism"],
            hash_len=params["hash_len"],
            salt_len=params["salt_len"],
        )
        self._dummy_hash: str | None = None
        self._dummy_lock = threading.Lock()

    def __repr__(self) -> str:
        params = self._hasher
        return (
            f"Argon2PasswordHasher(time_cost={params.time_cost}, memory_cost={params.memory_cost}, "
            f"parallelism={params.parallelism})"
        )

    def hash(self, password: str) -> str:
        """Return an Argon2id hash of ``password``."""
        _check_password(password)
        return self._hasher.hash(password)

    def verify(self, password: str, password_hash: str | None) -> bool:
        """True when ``password`` matches ``password_hash``; never raises on bad input."""
        usable = isinstance(password, str) and 0 < len(password) <= MAX_PASSWORD_LENGTH
        if password_hash is None or not usable:
            self._verify_dummy(password if usable else "-")
            return False
        return self._verify_quietly(password_hash, password)

    def needs_rehash(self, password_hash: str) -> bool:
        """True when ``password_hash`` was produced with different parameters or is unreadable."""
        try:
            return self._hasher.check_needs_rehash(password_hash)
        except (InvalidHashError, ValueError):
            return True

    def verify_and_update(self, password: str, password_hash: str | None) -> tuple[bool, str | None]:
        """Verify, and when the stored hash is outdated return a fresh one to persist.

        Returns ``(verified, new_hash)``; ``new_hash`` is ``None`` unless verification
        succeeded and the parameters changed.
        """
        if not self.verify(password, password_hash):
            return False, None
        if password_hash is not None and self.needs_rehash(password_hash):
            return True, self.hash(password)
        return True, None

    def _verify_quietly(self, password_hash: str, password: str) -> bool:
        try:
            return self._hasher.verify(password_hash, password)
        except VerifyMismatchError:
            return False
        except (VerificationError, InvalidHashError, ValueError, TypeError):
            self._verify_dummy(password)
            return False

    def _verify_dummy(self, password: str) -> None:
        with contextlib.suppress(VerificationError, InvalidHashError, ValueError, TypeError):
            self._hasher.verify(self._get_dummy_hash(), password)

    def _get_dummy_hash(self) -> str:
        with self._dummy_lock:
            if self._dummy_hash is None:
                self._dummy_hash = self._hasher.hash("papita-dummy-password-for-timing")
            return self._dummy_hash


def _check_password(password: str) -> None:
    if not isinstance(password, str) or not password:
        raise ValueError("password must be a non-empty string")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"password must be at most {MAX_PASSWORD_LENGTH} characters")
