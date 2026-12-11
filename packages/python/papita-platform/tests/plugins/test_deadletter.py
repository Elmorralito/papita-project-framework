from __future__ import annotations

import base64
import hashlib
import json
import secrets

import pytest

from papita.plugins import DeadLetter, DeadLetterSink, ErrorStage, InMemoryDeadLetterSink, luhn_valid
from papita.plugins.deadletter import (
    CARD_PLACEHOLDER,
    TOKEN_PLACEHOLDER,
    redact_payload,
    redact_text,
    safe_error_message,
    summarize_payload,
)


def luhn_number(length: int) -> str:
    body = "5" + "".join(str(secrets.randbelow(10)) for _ in range(length - 2))
    return next(body + d for d in "0123456789" if luhn_valid(body + d))


def not_luhn(number: str) -> str:
    last = (int(number[-1]) + 1) % 10
    return number[:-1] + str(last)


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def runtime_jwt() -> str:
    header = b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    claims = b64url(json.dumps({"sub": secrets.token_hex(8)}).encode())
    return f"{header}.{claims}.{b64url(secrets.token_bytes(32))}"


class TestLuhn:
    @pytest.mark.parametrize("length", [13, 16, 19])
    def test_generated_numbers_validate(self, length: int) -> None:
        number = luhn_number(length)
        assert luhn_valid(number)
        assert not luhn_valid(not_luhn(number))

    def test_rejects_non_digits(self) -> None:
        assert not luhn_valid("12a4")
        assert not luhn_valid("")


class TestRedactText:
    @pytest.mark.parametrize("length", [13, 15, 16, 19])
    def test_masks_luhn_valid_runs(self, length: int) -> None:
        number = luhn_number(length)
        assert redact_text(f"card {number} end") == f"card {CARD_PLACEHOLDER} end"

    def test_masks_separated_numbers(self) -> None:
        number = luhn_number(16)
        spaced = " ".join(number[i : i + 4] for i in range(0, 16, 4))
        dashed = "-".join(number[i : i + 4] for i in range(0, 16, 4))
        assert CARD_PLACEHOLDER in redact_text(spaced)
        assert CARD_PLACEHOLDER in redact_text(dashed)

    def test_keeps_non_card_digit_runs(self) -> None:
        number = luhn_number(16)
        assert redact_text(not_luhn(number)) == not_luhn(number)
        short = luhn_number(12)
        assert redact_text(short) == short
        long_run = luhn_number(16) + "0000"
        assert redact_text(long_run) == long_run

    def test_masks_bearer_jwt_and_api_tokens(self) -> None:
        bearer = secrets.token_urlsafe(24)
        jwt = runtime_jwt()
        prefixed = "sk-" + secrets.token_urlsafe(24)
        opaque = secrets.token_hex(24)
        text = f"Authorization: Bearer {bearer} jwt={jwt} key {prefixed} session {opaque}"
        cleaned = redact_text(text)
        for secret in (bearer, jwt, prefixed, opaque):
            assert secret not in cleaned
        assert TOKEN_PLACEHOLDER in cleaned

    def test_strips_control_and_bidi_characters(self) -> None:
        text = "ok\x00\x07\u202eevil\u2066x\u200b\ufeff\x9b\tkept\nline"
        assert redact_text(text) == "okevilx\tkept\nline"


class TestRedactPayload:
    def test_short_text_is_redacted_inline(self) -> None:
        number = luhn_number(16)
        assert redact_payload(f"pay {number}") == f"pay {CARD_PLACEHOLDER}"

    def test_long_body_is_reduced_to_hash_and_length(self) -> None:
        body = "lorem ipsum " * 200
        digest = hashlib.sha256(body.encode()).hexdigest()
        assert redact_payload(body) == f"[sha256:{digest} length:{len(body)}]"
        assert redact_payload("x" * 11, max_chars=10).startswith("[sha256:")

    def test_bytes(self) -> None:
        assert redact_payload(b"plain") == "plain"
        binary = b"\xff\xfe\x00\x01"
        assert redact_payload(binary) == summarize_payload(binary)
        assert summarize_payload(binary).endswith("length:4]")

    def test_invalid_limit(self) -> None:
        with pytest.raises(ValueError, match="max_chars"):
            redact_payload("x", max_chars=0)


class TestSafeErrorMessage:
    def test_single_line_bounded_redacted(self) -> None:
        token = runtime_jwt()
        message = safe_error_message(ValueError(f"line one\nline two {token} " + "y" * 500))
        assert "\n" not in message
        assert token not in message
        assert len(message) == 200
        assert message.endswith("...")


class TestDeadLetter:
    def test_build_redacts_everything(self) -> None:
        number = luhn_number(16)
        token = secrets.token_urlsafe(24)
        letter = DeadLetter.build(
            ref=f"ref\u202e-{number}",
            stage=ErrorStage.PARSE,
            error=ValueError(f"bad {number}"),
            payload=f"body {number} Bearer {token}",
            source="csv-file",
            content_type="text/csv",
            metadata={"file\x00": f"upload Bearer {token}"},
        )
        assert number not in letter.ref
        assert "\u202e" not in letter.ref
        assert number not in letter.payload
        assert token not in letter.payload
        assert letter.error_type == "ValueError"
        assert letter.payload_sha256 == hashlib.sha256(f"body {number} Bearer {token}".encode()).hexdigest()
        assert letter.payload_length == len(f"body {number} Bearer {token}")
        assert list(letter.metadata) == ["file"]
        assert token not in letter.metadata["file"]
        assert letter.created_at.tzinfo is not None

    def test_in_memory_sink(self) -> None:
        sink = InMemoryDeadLetterSink()
        assert isinstance(sink, DeadLetterSink)
        letter = DeadLetter.build(ref="r", stage=ErrorStage.VALIDATION, error=TypeError(), payload=b"{}")
        sink.write(letter)
        assert sink.letters == (letter,)
