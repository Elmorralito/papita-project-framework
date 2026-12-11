from __future__ import annotations

import secrets

import pytest

from papita.core.pagination import encode_cursor
from papita.mcp import redact
from papita.mcp.redaction import is_secret_key
from papita.plugins.deadletter import luhn_valid, redact_text

R = "[REDACTED]"
CARD = "[REDACTED_CARD]"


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
            "pwd",
            "db_pwd",
            "userPwd",
            "auth",
            "X-Auth",
            "authHeader",
            "pass",
            "pass_phrase_v2",
            "jwt",
            "idJwt",
            "JWTValue",
            "otp",
            "otp_code",
            "smsOtp",
            "card",
            "card_number",
            "cardNumber",
            "pan",
            "PAN",
            "cvv",
            "card-cvc",
            "cvvCode",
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

    @pytest.mark.parametrize(
        "key",
        [
            "path",
            "file_path",
            "author",
            "authors",
            "authenticated",
            "bypass",
            "compass",
            "passenger",
            "hotpath",
            "jwtx",
            "pandas",
            "panel",
            "cardinality",
            "discard",
            "cvvx",
        ],
    )
    def test_short_names_only_match_whole_segments(self, key: str) -> None:
        assert not is_secret_key(key)
        assert redact({key: "value"}) == {key: "value"}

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


class TestCardNumbers:
    @staticmethod
    def _card() -> str:
        return "4111" + "1" * 12

    def test_card_numbers_in_values_are_masked(self) -> None:
        card = self._card()
        spaced = " ".join(card[i : i + 4] for i in range(0, 16, 4))
        data = {
            "note": f"charge {card} now",
            "items": [f"pan {spaced} exp 1229", ("x", f"{card} 123")],
            "nested": {"comment": "\u200b".join(card)},
        }
        cleaned = redact(data)
        text = repr(cleaned)
        assert "4111" not in text
        assert cleaned["note"] == "charge [REDACTED_CARD] now"
        assert cleaned["items"][1][0] == "x"

    def test_non_card_strings_are_unchanged(self) -> None:
        text = "order 12 \u200b \uff46\uff55\uff4c\uff4c"
        assert redact({"a": text}) == {"a": text}
        assert redact({"id": "2026-12-11", "n": 42}) == {"id": "2026-12-11", "n": 42}

    @pytest.mark.parametrize(
        "card",
        [
            "4111111111111111",
            "4111 1111 1111 1111",
            "4111-1111-1111-1111",
            "4111.1111.1111.1111",
            "4111  1111  1111  1111",
        ],
    )
    @pytest.mark.parametrize("suffix", ["", " 123", " 12/29", " 1229 123"])
    def test_test_card_is_masked_with_and_without_separators(self, card: str, suffix: str) -> None:
        assert redact({"note": f"pay {card}{suffix} now"}) == {"note": f"pay {CARD} now"}

    @pytest.mark.parametrize(
        "identifier",
        [
            "1234567890123456789",
            "123456789012345678901234",
            "4111111111111111123",
            "4111111111111111" + "0" * 8,
            "0" * 8 + "4111111111111111",
            "1234-5678-9012-3456-7890",
            "4111411141114111",
        ],
    )
    def test_long_numeric_ids_containing_a_luhn_window_stay_visible(self, identifier: str) -> None:
        assert redact({"volume_id": identifier, "note": f"id {identifier}"}) == {
            "volume_id": identifier,
            "note": f"id {identifier}",
        }

    @pytest.mark.parametrize("prefix", ["2026-12-11 ", "12/29 ", "123 ", "+1 555 010 0100 "])
    def test_card_preceded_by_other_digit_groups_is_masked(self, prefix: str) -> None:
        for card in ("4111 1111 1111 1111", "5555555555554444", "3782 822463 10005"):
            assert redact({"note": f"{prefix}{card} 12/29"}) == {"note": f"{prefix}{CARD}"}

    def test_luhn_valid_values_without_a_card_prefix_stay_visible(self) -> None:
        epoch_ms = next(f"176543210987{d}" for d in "0123456789" if luhn_valid(f"176543210987{d}"))
        data = {"ts": epoch_ms, "ts_ms": int(epoch_ms), "note": f"at {epoch_ms} ok"}
        assert redact(data) == data

    def test_text_around_a_card_keeps_its_original_characters(self) -> None:
        text = "/srv/\uff50\uff52\uff4f\uff44\u200b 4111111111111111"
        assert redact({"path": text}) == {"path": "/srv/\uff50\uff52\uff4f\uff44\u200b " + CARD}

    def test_card_integers_are_masked(self) -> None:
        data = {"value": 4111111111111111, "negative": -4111111111111111, "items": [4111111111111111]}
        assert redact(data) == {"value": CARD, "negative": CARD, "items": [CARD]}

    def test_non_card_integers_are_kept(self) -> None:
        data = {
            "id": 1234567890123456789,
            "long": 123456789012345678901234,
            "short": 411111111111,
            "flag": True,
            "huge": 10**5000,
        }
        assert redact(data) == data


class TestProviderTokens:
    @staticmethod
    def _tokens() -> dict[str, str]:
        body = secrets.token_hex(12)
        return {
            "openai": "-".join(["sk", body]),
            "slack": "-".join(["xoxb", body]),
            "access_key_id": "".join(["AKIA", secrets.token_hex(8).upper()]),
            "session_key_id": "".join(["ASIA", secrets.token_hex(8).upper()]),
            "payment_live": "_".join(["sk", "live", body]),
            "payment_restricted": "_".join(["rk", "live", body]),
            "payment_test": "_".join(["sk", "test", body]),
            "cloud_api_key": "".join(["AI", "za", secrets.token_hex(18)[:35]]),
            "repo_access": "-".join(["glpat", secrets.token_hex(10)]),
        }

    def test_each_provider_token_shape_is_masked(self) -> None:
        for kind, token in self._tokens().items():
            out = redact({"note": f"{kind} uses {token} here"})
            assert out == {"note": f"{kind} uses {R} here"}

    def test_dead_letters_share_the_same_rules(self) -> None:
        for token in self._tokens().values():
            assert token not in redact_text(f"value {token}")

    def test_hex_identifiers_and_cursors_stay_visible(self) -> None:
        plan_id = "0123456789abcdef" * 2
        digest = "ab" + "4111" * 4 + "cd" * 23
        cursor = encode_cursor({"id": 42, "after": "2026-12-11"}, key=b"k" * 32)
        data = {"plan_id": plan_id, "digest": digest, "next_cursor": cursor}
        assert redact(data) == data
