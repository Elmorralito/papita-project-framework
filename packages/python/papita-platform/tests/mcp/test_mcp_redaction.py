from __future__ import annotations

import secrets

import pytest

from papita.mcp import redact
from papita.mcp.redaction import is_secret_key

R = "[REDACTED]"


def _jwt() -> str:
    return "eyJ" + ".".join(secrets.token_hex(12) for _ in range(3))


class TestSecretKeys:
    @pytest.mark.parametrize(
        "key",
        [
            "password",
            "DB_PASSWORD",
            "api_key",
            "apiKey",
            "X-Api-Token",
            "Authorization",
            "client_secret",
            "session-id",
            "private_key",
            "refresh_token",
            "Cookie",
        ],
    )
    def test_secret_looking_keys_are_masked(self, key: str) -> None:
        assert redact({key: secrets.token_hex(8)}) == {key: R}

    def test_any_value_type_is_masked_and_unset_is_kept(self) -> None:
        data = {"token": {"nested": 1}, "secret": 42, "password": None, "api_key": "", "name": "svc"}
        assert redact(data) == {"token": R, "secret": R, "password": None, "api_key": "", "name": "svc"}

    def test_nested_lists_and_tuples(self) -> None:
        data = {"items": [{"password": "a1"}, ({"token": "b2"}, "plain")]}
        assert redact(data) == {"items": [{"password": R}, ({"token": R}, "plain")]}

    def test_allow_and_extra_keys(self) -> None:
        assert redact({"max_tokens": 10}, allow_keys=["max-tokens"]) == {"max_tokens": 10}
        assert redact({"max_tokens": 10}) == {"max_tokens": R}
        assert redact({"pin_code": "1234"}, extra_keys=["pin"]) == {"pin_code": R}
        assert is_secret_key("x-auth-token")
        assert not is_secret_key("username")

    def test_input_is_not_mutated(self) -> None:
        data = {"password": "abc12345"}
        redact(data)
        assert data == {"password": "abc12345"}


class TestSecretStrings:
    def test_bearer_token_in_any_string(self) -> None:
        token = secrets.token_urlsafe(24)
        out = redact({"note": f"sent header Bearer {token} upstream"})
        assert token not in out["note"]
        assert "Bearer [REDACTED]" in out["note"]

    def test_jwt_in_list(self) -> None:
        jwt = _jwt()
        out = redact(["log line " + jwt])
        assert jwt not in out[0]
        assert R in out[0]

    def test_dsn_password(self) -> None:
        pw = secrets.token_hex(8)
        out = redact(f"postgresql://app:{pw}@db.example.internal:5432/app")
        assert pw not in out
        assert f"app:{R}@" in out

    def test_pem_private_key(self) -> None:
        crypto = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ec")
        serialization = pytest.importorskip("cryptography.hazmat.primitives.serialization")
        key = crypto.generate_private_key(crypto.SECP256R1())
        pem = key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode()
        out = redact({"blob": f"before\n{pem}after"})
        assert "PRIVATE KEY" not in out["blob"]
        assert out["blob"].startswith("before\n")

    def test_scalars_pass_through_and_depth_is_bounded(self) -> None:
        assert redact(5) == 5
        nested: dict[str, object] = {}
        cursor = nested
        for _ in range(40):
            child: dict[str, object] = {}
            cursor["n"] = child
            cursor = child
        out = redact(nested)
        depth = 0
        while isinstance(out, dict):
            out = out["n"]
            depth += 1
        assert out == "[TRUNCATED]"
        assert depth == 33
