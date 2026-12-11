from __future__ import annotations

import secrets

import pytest

from papita.auth.passwords import MAX_PASSWORD_LENGTH, Argon2PasswordHasher

FAST = {"time_cost": 1, "memory_cost": 8, "parallelism": 1}


@pytest.fixture
def hasher() -> Argon2PasswordHasher:
    return Argon2PasswordHasher(**FAST)


@pytest.fixture
def password() -> str:
    return secrets.token_urlsafe(16)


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

    def test_repr_has_no_secrets(self, hasher: Argon2PasswordHasher) -> None:
        assert repr(hasher) == "Argon2PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)"

    def test_defaults(self) -> None:
        assert "time_cost=" in repr(Argon2PasswordHasher())


class TestRehash:
    def test_needs_rehash(self, hasher: Argon2PasswordHasher, password: str) -> None:
        stored = hasher.hash(password)
        assert not hasher.needs_rehash(stored)
        stronger = Argon2PasswordHasher(time_cost=2, memory_cost=16, parallelism=1)
        assert stronger.needs_rehash(stored)
        assert hasher.needs_rehash("garbage")

    def test_verify_and_update(self, hasher: Argon2PasswordHasher, password: str) -> None:
        stored = hasher.hash(password)
        assert hasher.verify_and_update(password, stored) == (True, None)
        assert hasher.verify_and_update("wrong", stored) == (False, None)
        assert hasher.verify_and_update(password, None) == (False, None)
        stronger = Argon2PasswordHasher(time_cost=2, memory_cost=16, parallelism=1)
        ok, new_hash = stronger.verify_and_update(password, stored)
        assert ok
        assert new_hash is not None
        assert new_hash != stored
        assert stronger.verify(password, new_hash)
        assert not stronger.needs_rehash(new_hash)
