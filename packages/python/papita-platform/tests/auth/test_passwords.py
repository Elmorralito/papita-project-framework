from __future__ import annotations

import secrets
from typing import Any

import pytest

from papita.auth.passwords import (
    MAX_PASSWORD_LENGTH,
    MIN_HASH_LEN,
    MIN_MEMORY_COST,
    MIN_SALT_LEN,
    MIN_TIME_COST,
    Argon2PasswordHasher,
)

FAST = {"time_cost": 1, "memory_cost": 8, "parallelism": 1, "allow_weak": True}


@pytest.fixture
def hasher() -> Argon2PasswordHasher:
    return Argon2PasswordHasher(**FAST)


@pytest.fixture
def password() -> str:
    return secrets.token_urlsafe(16)


class VerifySpy:
    """Wraps the underlying argon2 hasher and records which hashes were verified."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.verified: list[str] = []

    def verify(self, password_hash: str, password: str) -> bool:
        self.verified.append(password_hash)
        return bool(self.inner.verify(password_hash, password))

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


class TestHashing:
    def test_hash_and_verify(self, hasher: Argon2PasswordHasher, password: str) -> None:
        stored = hasher.hash(password)
        assert stored.startswith("$argon2id$")
        assert password not in stored
        assert hasher.verify(password, stored)
        assert not hasher.verify(password + "x", stored)
        assert hasher.hash(password) != stored

    @pytest.mark.parametrize("bad", ["", "x" * (MAX_PASSWORD_LENGTH + 1), None, 5])
    def test_hash_rejects_bad_input(self, hasher: Argon2PasswordHasher, bad: object) -> None:
        with pytest.raises(ValueError, match="password"):
            hasher.hash(bad)  # type: ignore[arg-type]

    def test_verify_never_raises(self, hasher: Argon2PasswordHasher, password: str) -> None:
        stored = hasher.hash(password)
        assert not hasher.verify(password, "not-a-hash")
        assert not hasher.verify(password, "")
        assert not hasher.verify("", stored)
        assert not hasher.verify("x" * (MAX_PASSWORD_LENGTH + 1), stored)
        assert not hasher.verify(None, stored)  # type: ignore[arg-type]

    def test_unknown_account_still_hashes(self, hasher: Argon2PasswordHasher, password: str) -> None:
        assert not hasher.verify(password, None)
        assert hasher._dummy_hash is not None
        assert not hasher.verify("", None)

    @pytest.mark.parametrize(
        "unusable", ["", "!", "*", "$2b$12$legacy-bcrypt-style", "not-a-hash", "$argon2id$disabled"]
    )
    def test_unusable_stored_hash_runs_dummy_verify(
        self, hasher: Argon2PasswordHasher, password: str, unusable: str
    ) -> None:
        dummy = hasher._get_dummy_hash()
        spy = VerifySpy(hasher._hasher)
        hasher._hasher = spy  # type: ignore[assignment]
        assert not hasher.verify(password, unusable)
        assert spy.verified == [unusable, dummy]

    def test_corrupt_argon2_hash_runs_dummy_verify(self, hasher: Argon2PasswordHasher, password: str) -> None:
        corrupt = hasher.hash(password).rsplit("$", 1)[0] + "$!!!!"
        dummy = hasher._get_dummy_hash()
        spy = VerifySpy(hasher._hasher)
        hasher._hasher = spy  # type: ignore[assignment]
        assert not hasher.verify(password, corrupt)
        assert spy.verified == [corrupt, dummy]

    def test_wrong_password_does_not_run_dummy_verify(
        self, hasher: Argon2PasswordHasher, password: str
    ) -> None:
        stored = hasher.hash(password)
        spy = VerifySpy(hasher._hasher)
        hasher._hasher = spy  # type: ignore[assignment]
        assert not hasher.verify(password + "x", stored)
        assert spy.verified == [stored]

    def test_repr_has_no_secrets(self, hasher: Argon2PasswordHasher) -> None:
        assert repr(hasher) == "Argon2PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)"

    def test_defaults(self) -> None:
        assert "time_cost=" in repr(Argon2PasswordHasher())


class TestParameterFloors:
    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("time_cost", MIN_TIME_COST - 1),
            ("memory_cost", MIN_MEMORY_COST - 1),
            ("hash_len", 4),
            ("hash_len", MIN_HASH_LEN - 1),
            ("salt_len", MIN_SALT_LEN - 1),
        ],
    )
    def test_weak_parameters_rejected(self, name: str, value: int) -> None:
        with pytest.raises(ValueError, match=name):
            Argon2PasswordHasher(**{name: value})

    def test_floors_are_accepted(self) -> None:
        floor = Argon2PasswordHasher(
            time_cost=MIN_TIME_COST,
            memory_cost=MIN_MEMORY_COST,
            parallelism=1,
            hash_len=MIN_HASH_LEN,
            salt_len=MIN_SALT_LEN,
        )
        assert f"memory_cost={MIN_MEMORY_COST}" in repr(floor)

    def test_floor_values(self) -> None:
        assert (MIN_TIME_COST, MIN_MEMORY_COST, MIN_HASH_LEN, MIN_SALT_LEN) == (2, 19_456, 16, 16)

    def test_allow_weak_is_explicit(self) -> None:
        assert repr(Argon2PasswordHasher(time_cost=1, memory_cost=8, parallelism=1, allow_weak=True))

    def test_production_hasher_rehashes_weak_hashes(
        self, hasher: Argon2PasswordHasher, password: str
    ) -> None:
        assert Argon2PasswordHasher().needs_rehash(hasher.hash(password))


class TestRehash:
    def test_needs_rehash(self, hasher: Argon2PasswordHasher, password: str) -> None:
        stored = hasher.hash(password)
        assert not hasher.needs_rehash(stored)
        stronger = Argon2PasswordHasher(time_cost=2, memory_cost=16, parallelism=1, allow_weak=True)
        assert stronger.needs_rehash(stored)
        assert hasher.needs_rehash("garbage")

    def test_verify_and_update(self, hasher: Argon2PasswordHasher, password: str) -> None:
        stored = hasher.hash(password)
        assert hasher.verify_and_update(password, stored) == (True, None)
        assert hasher.verify_and_update("wrong", stored) == (False, None)
        assert hasher.verify_and_update(password, None) == (False, None)
        stronger = Argon2PasswordHasher(time_cost=2, memory_cost=16, parallelism=1, allow_weak=True)
        ok, new_hash = stronger.verify_and_update(password, stored)
        assert ok
        assert new_hash is not None
        assert new_hash != stored
        assert stronger.verify(password, new_hash)
        assert not stronger.needs_rehash(new_hash)
