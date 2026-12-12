from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time

import pytest

from papita.plugins import DeadLetter, DeadLetterSink, ErrorStage, InMemoryDeadLetterSink, luhn_valid
from papita.plugins.deadletter import (
    CARD_PLACEHOLDER,
    TOKEN_PLACEHOLDER,
    contains_luhn_window,
    mask_card_numbers,
    payload_digest,
    redact_payload,
    redact_text,
    safe_error_message,
    summarize_payload,
    validate_digest_key,
)

DIGEST_KEY = secrets.token_bytes(32)


def luhn_number(length: int) -> str:
    body = "5" + "".join(str(secrets.randbelow(10)) for _ in range(length - 2))
    return next(body + d for d in "0123456789" if luhn_valid(body + d))


def not_luhn(number: str) -> str:
    last = (int(number[-1]) + 1) % 10
    return number[:-1] + str(last)


def no_luhn_window_run(length: int) -> str:
    """Digits where no 13-19 digit window passes Luhn (built greedily)."""
    digits = ""
    while len(digits) < length:
        digits += next(
            d
            for d in "123456789"
            if not any(luhn_valid((digits + d)[-size:]) for size in range(13, 20) if len(digits) + 1 >= size)
        )
    return digits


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

    @pytest.mark.parametrize("separator", [".", "/", "_", "  ", "\t", " \t", "\n"])
    def test_masks_numbers_with_other_separators(self, separator: str) -> None:
        pan = "4111" * 4
        disguised = separator.join(pan[i : i + 4] for i in range(0, 16, 4))
        assert redact_text(f"card {disguised} end") == f"card {CARD_PLACEHOLDER} end"
        assert mask_card_numbers(f"card {disguised} end") == f"card {CARD_PLACEHOLDER} end"

    def test_keeps_non_card_digit_runs(self) -> None:
        number = no_luhn_window_run(16)
        assert redact_text(number) == number
        short = luhn_number(12)
        assert redact_text(short) == short
        long_run = no_luhn_window_run(40)
        assert redact_text(long_run) == long_run

    def test_masks_card_followed_by_more_digits(self) -> None:
        number = luhn_number(16)
        assert redact_text(number + "0000") == CARD_PLACEHOLDER
        assert redact_text("0" + number) == CARD_PLACEHOLDER

    @pytest.mark.parametrize("suffix", [" 12/29", " 1229", " 123", "-123", " 1229 123"])
    def test_masks_card_with_expiry_or_cvv(self, suffix: str) -> None:
        pan = "4111" * 4
        spaced = " ".join(pan[i : i + 4] for i in range(0, 16, 4))
        for card in (pan, spaced):
            cleaned = redact_text(f"pay {card}{suffix} now")
            assert pan not in cleaned.replace(" ", "")
            assert "4111" not in cleaned
            assert CARD_PLACEHOLDER in cleaned

    def test_masks_any_luhn_window_in_long_runs(self) -> None:
        number = luhn_number(19)
        run = no_luhn_window_run(30) + number + no_luhn_window_run(30)
        assert contains_luhn_window(run)
        assert redact_text(run) == CARD_PLACEHOLDER
        assert not contains_luhn_window(no_luhn_window_run(200))
        assert not contains_luhn_window("12ab")

    def test_window_check_matches_naive_scan(self) -> None:
        for _ in range(200):
            digits = "".join(str(secrets.randbelow(10)) for _ in range(secrets.randbelow(30) + 1))
            naive = any(
                luhn_valid(digits[start : start + size])
                for size in range(13, 20)
                for start in range(len(digits) - size + 1)
            )
            assert contains_luhn_window(digits) is naive

    @pytest.mark.parametrize(
        "separator", ["\u00ad", "\u180e", "\u200b", "\u200c", "\u200d", "\u2028", "\u2029", "\ufeff"]
    )
    def test_invisible_separators_do_not_defeat_masking(self, separator: str) -> None:
        number = luhn_number(16)
        disguised = separator.join(number[i : i + 4] for i in range(0, 16, 4))
        cleaned = redact_text(f"card {disguised} end")
        assert cleaned == f"card {CARD_PLACEHOLDER} end"

    def test_fullwidth_and_unicode_digits_are_normalized(self) -> None:
        number = luhn_number(16)
        fullwidth = "".join(chr(0xFF10 + int(d)) for d in number)
        arabic_indic = "".join(chr(0x0660 + int(d)) for d in number)
        unicode_dashes = "\u2011".join(number[i : i + 4] for i in range(0, 16, 4))
        no_break = "\u00a0".join(number[i : i + 4] for i in range(0, 16, 4))
        for disguised in (fullwidth, arabic_indic, unicode_dashes, no_break):
            assert redact_text(f"card {disguised}") == f"card {CARD_PLACEHOLDER}"

    def test_mask_card_numbers_replaces_only_the_card_in_the_original_text(self) -> None:
        number = luhn_number(16)
        assert mask_card_numbers("x\u200b \uff46\uff49\uff4c\uff45") == "x\u200b \uff46\uff49\uff4c\uff45"
        disguised = "\u200b".join(number)
        assert mask_card_numbers(f"x\u200b {disguised}") == f"x\u200b {CARD_PLACEHOLDER}"

    @pytest.mark.parametrize("whole_run", [False, True])
    def test_text_around_a_card_keeps_its_original_characters(self, whole_run: bool) -> None:
        fullwidth_path = "/srv/\uff50\uff52\uff4f\uff44"
        fullwidth_card = "".join(chr(0xFF10 + int(d)) for d in "4111111111111111")
        text = f"{fullwidth_path}\u202e 4111 1111 1111 1111 then {fullwidth_card} end\u200b"
        expected = f"{fullwidth_path}\u202e {CARD_PLACEHOLDER} then {CARD_PLACEHOLDER} end\u200b"
        assert mask_card_numbers(text, whole_run=whole_run) == expected

    @pytest.mark.parametrize("whole_run", [False, True])
    def test_card_ending_inside_an_expanding_character_masks_that_character(self, whole_run: bool) -> None:
        digit_full_stop = "\u2488"  # NFKC: "1."
        text = f"pay 4111.1111.1111.111{digit_full_stop} ok"
        assert mask_card_numbers(text, whole_run=whole_run) == f"pay {CARD_PLACEHOLDER} ok"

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

    def test_masks_provider_token_shapes(self) -> None:
        body = secrets.token_hex(12)
        tokens = (
            "-".join(["xoxp", body]),
            "".join(["AKIA", secrets.token_hex(8).upper()]),
            "".join(["ASIA", secrets.token_hex(8).upper()]),
        )
        for token in tokens:
            assert redact_text(f"value {token} end") == f"value {TOKEN_PLACEHOLDER} end"

    def test_whole_run_mode_keeps_ids_and_masks_cards(self) -> None:
        number = luhn_number(16)
        assert mask_card_numbers(f"id {number}0000", whole_run=True) == f"id {number}0000"
        assert mask_card_numbers(f"id {number}0000") == f"id {CARD_PLACEHOLDER}"
        assert mask_card_numbers(f"pay {number} 12/29 123", whole_run=True) == f"pay {CARD_PLACEHOLDER}"
        assert mask_card_numbers(f"sha ab{number}cd", whole_run=True) == f"sha ab{number}cd"

    @pytest.mark.parametrize(
        ("prefix", "suffix"),
        [
            ("2026-12-11 ", ""),
            ("12/29 ", ""),
            ("123 ", ""),
            ("+1 555 010 0100 ", ""),
            ("2026-12-11 ", " 12/29 123"),
        ],
    )
    @pytest.mark.parametrize("card", ["4111111111111111", "4111 1111 1111 1111", "5555-5555-5555-4444"])
    def test_whole_run_masks_a_card_preceded_by_other_digit_groups(
        self, prefix: str, suffix: str, card: str
    ) -> None:
        text = f"note {prefix}{card}{suffix} done"
        assert mask_card_numbers(text, whole_run=True) == f"note {prefix}{CARD_PLACEHOLDER} done"

    def test_whole_run_masks_amex_and_discover_cards_after_a_date(self) -> None:
        for card in ("378282246310005", "6011 1111 1111 1117"):
            assert mask_card_numbers(f"2026-12-11 {card}", whole_run=True) == f"2026-12-11 {CARD_PLACEHOLDER}"

    def test_whole_run_keeps_long_ids_and_digests_visible(self) -> None:
        number = luhn_number(16)
        epoch_ms = next(f"176543210987{d}" for d in "0123456789" if luhn_valid(f"176543210987{d}"))
        snowflake = next(f"18765432109876543{d}" for d in "0123456789" if luhn_valid(f"18765432109876543{d}"))
        values = (
            f"{number}0000",
            "0000" + number,
            not_luhn(number),
            epoch_ms,
            snowflake,
            f"2026-12-11 {epoch_ms}",
            f"ab{number}cd",
            "ab" + "4111" * 4 + "cd" * 23,
        )
        for value in values:
            assert mask_card_numbers(f"id {value} end", whole_run=True) == f"id {value} end"
        assert mask_card_numbers(f"id {epoch_ms}") == f"id {CARD_PLACEHOLDER}"

    @pytest.mark.parametrize("separator", [" - ", " / ", "\t.\t", "   _   ", "   ", " \u2013 "])
    @pytest.mark.parametrize("whole_run", [False, True])
    def test_spaced_separators_do_not_defeat_masking(self, separator: str, whole_run: bool) -> None:
        pan = "4111111111111111"
        disguised = separator.join(pan[i : i + 4] for i in range(0, 16, 4))
        assert (
            mask_card_numbers(f"card {disguised} end", whole_run=whole_run) == f"card {CARD_PLACEHOLDER} end"
        )
        if not whole_run:
            assert redact_text(f"card {disguised} end") == f"card {CARD_PLACEHOLDER} end"

    @pytest.mark.parametrize("whole_run", [False, True])
    def test_card_matching_is_linear_on_hostile_input(self, whole_run: bool) -> None:
        hostile = (
            "5 " * 50_000,
            "1    " * 50_000,
            "1   -   " * 50_000,
            "5 -" * 50_000,
            "1234567890" * 20_000,
        )
        started = time.perf_counter()
        for text in hostile:
            mask_card_numbers(text, whole_run=whole_run)
        assert mask_card_numbers(hostile[0], whole_run=True) == hostile[0]
        assert time.perf_counter() - started < 5

    def test_strips_control_and_bidi_characters(self) -> None:
        text = "ok\x00\x07\u202eevil\u2066x\u200b\ufeff\x9b\tkept\nline"
        assert redact_text(text) == "okevilx\tkept\nline"


class TestRedactPayload:
    def test_short_text_is_redacted_inline(self) -> None:
        number = luhn_number(16)
        assert redact_payload(f"pay {number}") == f"pay {CARD_PLACEHOLDER}"

    def test_long_body_is_reduced_to_keyed_digest_and_length(self) -> None:
        body = "lorem ipsum " * 200
        digest = hmac.new(DIGEST_KEY, body.encode(), hashlib.sha256).hexdigest()
        assert redact_payload(body, digest_key=DIGEST_KEY) == f"[hmac-sha256:{digest} length:{len(body)}]"
        assert redact_payload("x" * 11, max_chars=10, digest_key=DIGEST_KEY).startswith("[hmac-sha256:")

    def test_long_body_without_key_has_no_digest(self) -> None:
        body = "lorem ipsum " * 200
        plain = hashlib.sha256(body.encode()).hexdigest()
        summary = redact_payload(body)
        assert summary == f"[redacted length:{len(body)}]"
        assert plain not in summary

    def test_bytes(self) -> None:
        assert redact_payload(b"plain") == "plain"
        binary = b"\xff\xfe\x00\x01"
        assert redact_payload(binary) == summarize_payload(binary)
        assert summarize_payload(binary).endswith("length:4]")
        assert redact_payload(binary, digest_key=DIGEST_KEY) == summarize_payload(
            binary, digest_key=DIGEST_KEY
        )

    def test_invalid_limit(self) -> None:
        with pytest.raises(ValueError, match="max_chars"):
            redact_payload("x", max_chars=0)

    def test_digest_key_validation(self) -> None:
        validate_digest_key(None)
        with pytest.raises(ValueError, match="digest_key"):
            redact_payload("x", digest_key=b"short")
        with pytest.raises(TypeError, match="digest_key"):
            payload_digest("x", digest_key="not-bytes" * 4)  # type: ignore[arg-type]

    def test_short_card_payload_digest_is_not_plain_sha256(self) -> None:
        number = luhn_number(16)
        digest, length = payload_digest(number, digest_key=DIGEST_KEY)
        assert digest is not None
        assert digest != hashlib.sha256(number.encode()).hexdigest()
        assert length == 16
        assert payload_digest(number) == (None, 16)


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
            digest_key=DIGEST_KEY,
        )
        raw = f"body {number} Bearer {token}".encode()
        assert number not in letter.ref
        assert "\u202e" not in letter.ref
        assert number not in letter.payload
        assert token not in letter.payload
        assert letter.error_type == "ValueError"
        assert letter.payload_sha256 == hmac.new(DIGEST_KEY, raw, hashlib.sha256).hexdigest()
        assert letter.payload_sha256 != hashlib.sha256(raw).hexdigest()
        assert letter.payload_length == len(raw)
        assert list(letter.metadata) == ["file"]
        assert token not in letter.metadata["file"]
        assert letter.created_at.tzinfo is not None

    def test_build_without_key_omits_digest(self) -> None:
        letter = DeadLetter.build(ref="r", stage=ErrorStage.PARSE, error=ValueError(), payload="123456")
        assert letter.payload_sha256 is None
        assert letter.payload_length == 6

    def test_in_memory_sink(self) -> None:
        sink = InMemoryDeadLetterSink()
        assert isinstance(sink, DeadLetterSink)
        letter = DeadLetter.build(ref="r", stage=ErrorStage.VALIDATION, error=TypeError(), payload=b"{}")
        sink.write(letter)
        assert sink.letters == (letter,)
