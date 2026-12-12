from __future__ import annotations

import hashlib

import pytest

from papita.auth import api_tokens
from papita.core.logging import redact


class TestGenerate:
    def test_shape_and_hash(self) -> None:
        token = api_tokens.generate("pat_")
        assert token.plaintext.startswith("pat_")
        assert len(token.plaintext) == len("pat_") + 43
        assert token.token_hash == hashlib.sha256(token.plaintext.encode()).hexdigest()
        assert token.prefix == token.plaintext[: len("pat_") + 8]
        assert token.plaintext not in repr(token)
        assert api_tokens.generate("pat_").plaintext != token.plaintext

    def test_logging_redacts_generated_tokens(self) -> None:
        token = api_tokens.generate("svc_")
        assert token.plaintext not in redact(f"Authorization uses {token.plaintext} today")

    @pytest.mark.parametrize("prefix", ["", "pat", "p_", "PAT_", "toolong_", "pa1_", "pat-"])
    def test_prefix_validation(self, prefix: str) -> None:
        with pytest.raises(ValueError, match="prefix"):
            api_tokens.generate(prefix)

    def test_visible_prefix(self) -> None:
        with pytest.raises(ValueError):
            api_tokens.visible_prefix("nounderscore")


class TestVerify:
    def test_roundtrip(self) -> None:
        token = api_tokens.generate("pat_")
        assert api_tokens.verify(token.plaintext, token.token_hash)
        assert api_tokens.verify(token.plaintext, api_tokens.hash_token(token.plaintext))

    def test_mismatch(self) -> None:
        one, two = api_tokens.generate("pat_"), api_tokens.generate("pat_")
        assert not api_tokens.verify(one.plaintext, two.token_hash)
        assert not api_tokens.verify(one.plaintext + "x", one.token_hash)

    def test_missing_or_malformed_row(self) -> None:
        token = api_tokens.generate("pat_")
        assert not api_tokens.verify(token.plaintext, None)
        assert not api_tokens.verify(token.plaintext, "not-a-hash")
        assert not api_tokens.verify(token.plaintext, token.token_hash.upper())

    def test_missing_or_oversized_presented(self) -> None:
        empty_hash = hashlib.sha256(b"").hexdigest()
        assert not api_tokens.verify(None, empty_hash)
        assert not api_tokens.verify("", empty_hash)
        assert not api_tokens.verify("x" * 1000, empty_hash)

    def test_looks_like_token(self) -> None:
        token = api_tokens.generate("pat_")
        assert api_tokens.looks_like_token(token.plaintext, "pat_")
        assert not api_tokens.looks_like_token(token.plaintext, "svc_")
        assert not api_tokens.looks_like_token("pat_short", "pat_")
        assert not api_tokens.looks_like_token("pat_" + "a" * 500, "pat_")
