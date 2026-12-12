from __future__ import annotations

import base64
import secrets
import time
from datetime import timedelta

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

import papita.crypto
from papita.crypto import DecryptionError, KeyRing
from papita.crypto.keyring import MAX_TOKEN_LENGTH

INFO = b"papita:test-purpose:v1"


def new_secret() -> str:
    return secrets.token_urlsafe(32)


@pytest.fixture
def primary() -> str:
    return new_secret()


@pytest.fixture
def ring(primary: str) -> KeyRing:
    return KeyRing.from_secrets(primary, info=INFO)


class TestRoundTrip:
    def test_str_and_bytes(self, ring: KeyRing) -> None:
        token = ring.encrypt("hello")
        assert isinstance(token, str)
        assert "hello" not in token
        assert ring.decrypt(token) == b"hello"
        assert ring.decrypt(token.encode("ascii")) == b"hello"
        assert ring.decrypt_text(ring.encrypt(b"\xc3\xa9t\xc3\xa9")) == "\u00e9t\u00e9"

    def test_ciphertext_is_randomized(self, ring: KeyRing) -> None:
        assert ring.encrypt("same") != ring.encrypt("same")

    def test_secretstr_accepted(self, primary: str) -> None:
        plain = KeyRing.from_secrets(primary, info=INFO)
        wrapped = KeyRing.from_secrets(SecretStr(primary), info=INFO)
        assert wrapped.decrypt(plain.encrypt("x")) == b"x"

    def test_derivation_is_deterministic(self, primary: str) -> None:
        token = KeyRing.from_secrets(primary, info=INFO).encrypt("x")
        assert KeyRing.from_secrets(primary, info=INFO).decrypt(token) == b"x"

    def test_encrypt_rejects_other_types(self, ring: KeyRing) -> None:
        with pytest.raises(TypeError, match="bytes or str"):
            ring.encrypt(123)  # type: ignore[arg-type]


class TestSeparation:
    def test_purpose_separates_keys(self, primary: str) -> None:
        token = KeyRing.from_secrets(primary, info=INFO).encrypt("x")
        with pytest.raises(DecryptionError):
            KeyRing.from_secrets(primary, info=b"papita:other-purpose:v1").decrypt(token)

    def test_salt_separates_keys(self, primary: str) -> None:
        salt = secrets.token_bytes(16)
        salted = KeyRing.from_secrets(primary, info=INFO, salt=salt)
        token = salted.encrypt("x")
        assert KeyRing.from_secrets(primary, info=INFO, salt=salt).decrypt(token) == b"x"
        with pytest.raises(DecryptionError):
            KeyRing.from_secrets(primary, info=INFO).decrypt(token)

    def test_other_secret_cannot_decrypt(self, ring: KeyRing) -> None:
        with pytest.raises(DecryptionError):
            KeyRing.from_secrets(new_secret(), info=INFO).decrypt(ring.encrypt("x"))


class TestRotation:
    def test_previous_keys_decrypt_and_rotate(self, primary: str) -> None:
        old_ring = KeyRing.from_secrets(primary, info=INFO)
        old_token = old_ring.encrypt("payload")
        new_ring = KeyRing.from_secrets(new_secret(), primary, info=INFO)
        assert new_ring.decrypt(old_token) == b"payload"

        rotated = new_ring.rotate(old_token)
        assert rotated != old_token
        assert new_ring.decrypt(rotated) == b"payload"
        with pytest.raises(DecryptionError):
            old_ring.decrypt(rotated)

    def test_new_tokens_use_primary(self, primary: str) -> None:
        newest = new_secret()
        ring = KeyRing.from_secrets(newest, primary, info=INFO)
        assert KeyRing.from_secrets(newest, info=INFO).decrypt(ring.encrypt("x")) == b"x"
        with pytest.raises(DecryptionError):
            KeyRing.from_secrets(primary, info=INFO).decrypt(ring.encrypt("x"))

    def test_rotate_rejects_foreign_token(self, ring: KeyRing) -> None:
        with pytest.raises(DecryptionError):
            ring.rotate(KeyRing.from_secrets(new_secret(), info=INFO).encrypt("x"))
        with pytest.raises(DecryptionError):
            ring.rotate("")

    def test_duplicate_secrets_rejected(self, primary: str) -> None:
        with pytest.raises(ValueError, match="different"):
            KeyRing.from_secrets(primary, primary, info=INFO)


class TestTtl:
    @pytest.fixture
    def fernet(self) -> Fernet:
        return Fernet(Fernet.generate_key())

    def test_expired_token_rejected(self, fernet: Fernet) -> None:
        ring = KeyRing([fernet])
        stale = fernet.encrypt_at_time(b"x", int(time.time()) - 3600).decode("ascii")
        assert ring.decrypt(stale) == b"x"
        assert ring.decrypt(stale, ttl=7200) == b"x"
        with pytest.raises(DecryptionError):
            ring.decrypt(stale, ttl=60)
        with pytest.raises(DecryptionError):
            ring.decrypt_text(stale, ttl=timedelta(minutes=1))

    def test_fresh_token_with_timedelta(self, fernet: Fernet) -> None:
        ring = KeyRing([fernet])
        assert ring.decrypt(ring.encrypt("x"), ttl=timedelta(minutes=5)) == b"x"

    @pytest.mark.parametrize("ttl", [0, -1, timedelta(0)])
    def test_non_positive_ttl(self, ring: KeyRing, ttl: int | timedelta) -> None:
        with pytest.raises(ValueError, match="positive"):
            ring.decrypt(ring.encrypt("x"), ttl=ttl)


class TestInvalidTokens:
    def test_tampered(self, ring: KeyRing) -> None:
        raw = bytearray(base64.urlsafe_b64decode(ring.encrypt("x")))
        raw[-1] ^= 0x01
        with pytest.raises(DecryptionError):
            ring.decrypt(base64.urlsafe_b64encode(bytes(raw)))

    @pytest.mark.parametrize("token", ["", b"", "not-a-token", "caf\u00e9", "x" * (MAX_TOKEN_LENGTH + 1)])
    def test_malformed(self, ring: KeyRing, token: str | bytes) -> None:
        with pytest.raises(DecryptionError):
            ring.decrypt(token)

    def test_wrong_type(self, ring: KeyRing) -> None:
        with pytest.raises(DecryptionError):
            ring.decrypt(123)  # type: ignore[arg-type]

    def test_non_utf8_plaintext(self, ring: KeyRing) -> None:
        token = ring.encrypt(b"\xff\xfe")
        assert ring.decrypt(token) == b"\xff\xfe"
        with pytest.raises(DecryptionError):
            ring.decrypt_text(token)

    def test_error_is_generic(self, ring: KeyRing) -> None:
        token = KeyRing.from_secrets(new_secret(), info=INFO).encrypt("secret-value")
        with pytest.raises(DecryptionError) as info:
            ring.decrypt(token)
        assert str(info.value) == "The ciphertext could not be decrypted."
        assert token not in str(info.value)
        assert info.value.__suppress_context__
        assert info.value.__cause__ is None


class TestConfiguration:
    @pytest.mark.parametrize("secret", ["", "short", "a" * 40])
    def test_weak_secrets_rejected(self, secret: str) -> None:
        with pytest.raises(ValueError, match="primary"):
            KeyRing.from_secrets(secret, info=INFO)

    def test_weak_previous_secret_named(self, primary: str) -> None:
        with pytest.raises(ValueError, match=r"previous\[0\]"):
            KeyRing.from_secrets(primary, "short", info=INFO)

    @pytest.mark.parametrize("info", [b"", b"abc", b"x" * 256, "papita:text"])
    def test_info_validation(self, primary: str, info: bytes) -> None:
        with pytest.raises(ValueError, match="info"):
            KeyRing.from_secrets(primary, info=info)

    def test_salt_must_be_bytes(self, primary: str) -> None:
        with pytest.raises(TypeError, match="salt"):
            KeyRing.from_secrets(primary, info=INFO, salt="salt")  # type: ignore[arg-type]

    def test_empty_ring(self) -> None:
        with pytest.raises(ValueError, match="at least one key"):
            KeyRing([])

    def test_repr_hides_material(self, primary: str) -> None:
        ring = KeyRing.from_secrets(primary, new_secret(), info=INFO)
        assert repr(ring) == "KeyRing(keys=2)"
        assert primary not in repr(ring)


def test_public_api() -> None:
    assert papita.crypto.__all__ == ["DecryptionError", "KeyRing"]
    assert issubclass(DecryptionError, Exception)
