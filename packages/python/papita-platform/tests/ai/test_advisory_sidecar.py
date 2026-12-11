from __future__ import annotations

import dataclasses
import secrets

import pytest

from papita.ai import (
    DEFAULT_SIDECAR_HEADER,
    AcceptedResult,
    AdvisoryResult,
    AIConfigurationError,
    AIMessage,
    AIRequest,
    AIRequestError,
    AIResponse,
    SidecarAuth,
)
from papita.core.errors import UnauthorizedError


class TestAdvisory:
    def test_always_advisory(self) -> None:
        suggestion = AdvisoryResult(value={"action": "archive"}, adapter="ollama", model="m")
        assert suggestion.advisory is True
        with pytest.raises(TypeError):
            AdvisoryResult(value=1, advisory=False)  # type: ignore[call-arg]
        with pytest.raises((TypeError, ValueError), match="init=False"):
            dataclasses.replace(suggestion, advisory=False)  # type: ignore[call-arg]
        with pytest.raises(dataclasses.FrozenInstanceError):
            suggestion.value = {}  # type: ignore[misc]
        assert "archive" not in repr(suggestion)

    def test_from_response(self) -> None:
        response = AIResponse(text="archive it", model="m1", adapter="hosted")
        suggestion = AdvisoryResult.from_response(
            response, {"action": "archive"}, confidence=0.7, rationale="r"
        )
        assert (suggestion.adapter, suggestion.model, suggestion.confidence) == ("hosted", "m1", 0.7)

    @pytest.mark.parametrize("confidence", [-0.1, 1.1, float("nan"), float("inf")])
    def test_confidence_bounds(self, confidence: float) -> None:
        with pytest.raises(ValueError, match="confidence"):
            AdvisoryResult(value=1, confidence=confidence)

    def test_accept_is_the_only_way_to_act(self) -> None:
        suggestion = AdvisoryResult(value=42)
        accepted = suggestion.accept(by="  user@example.com ", reason=" reviewed in the UI ")
        assert isinstance(accepted, AcceptedResult)
        assert accepted.advisory is False
        assert accepted.value == 42
        assert accepted.accepted_by == "user@example.com"
        assert accepted.reason == "reviewed in the UI"
        assert accepted.suggestion is suggestion
        assert accepted.accepted_at.tzinfo is not None
        with pytest.raises(TypeError, match="accept"):
            AcceptedResult(value=42, accepted_by="x", reason="y", suggestion=suggestion)
        with pytest.raises(TypeError, match="accept"):
            dataclasses.replace(accepted, reason="changed")

    @pytest.mark.parametrize(
        ("by", "reason", "error"),
        [
            ("", "ok", ValueError),
            ("user", "   ", ValueError),
            ("user\u202e", "ok", ValueError),
            ("user", "line\x00", ValueError),
            ("u" * 257, "ok", ValueError),
            ("user", "r" * 1001, ValueError),
            (None, "ok", TypeError),
        ],
    )
    def test_accept_validation(self, by: str, reason: str, error: type[Exception]) -> None:
        with pytest.raises(error):
            AdvisoryResult(value=1).accept(by=by, reason=reason)


class TestModels:
    def test_request_validation(self) -> None:
        with pytest.raises(AIRequestError, match="at least one"):
            AIRequest([])
        with pytest.raises(AIRequestError, match="role"):
            AIMessage("tool", "x")  # type: ignore[arg-type]
        with pytest.raises(AIRequestError, match="string"):
            AIMessage("user", 3)  # type: ignore[arg-type]
        with pytest.raises(AIRequestError, match="AIMessage"):
            AIRequest(["hi"])  # type: ignore[list-item]
        with pytest.raises(AIRequestError, match="temperature"):
            AIRequest.from_prompt("hi", temperature=3)
        with pytest.raises(AIRequestError, match="max_tokens"):
            AIRequest.from_prompt("hi", max_tokens=0)
        with pytest.raises(AIRequestError, match="model"):
            AIRequest.from_prompt("hi", model=" ")
        request = AIRequest.from_prompt("hello", system="sys")
        assert request.total_chars == 8
        assert "hello" not in repr(request)


class TestSidecarAuth:
    def test_refuses_missing_or_weak_secrets(self) -> None:
        for weak in (
            None,
            "",
            secrets.token_urlsafe(16)[:31],
            "change-me-" + secrets.token_hex(16),
            "a" * 40,
        ):
            with pytest.raises(AIConfigurationError):
                SidecarAuth(weak)

    def test_error_does_not_echo_secret(self) -> None:
        weak = secrets.token_hex(8)
        with pytest.raises(AIConfigurationError) as info:
            SidecarAuth(weak)
        assert weak not in str(info.value)

    def test_verify_constant_time(self) -> None:
        secret = secrets.token_urlsafe(32)
        auth = SidecarAuth(secret)
        assert auth.verify(secret)
        assert auth.verify(secret.encode())
        assert not auth.verify(secret[:-1])
        assert not auth.verify(secret + "x")
        assert not auth.verify("")
        assert not auth.verify(None)
        assert not auth.verify("\udcff" * 4)
        auth.require(secret)
        with pytest.raises(UnauthorizedError):
            auth.require("wrong")

    def test_headers_repr_and_custom_header(self) -> None:
        secret = secrets.token_urlsafe(32)
        auth = SidecarAuth(secret, header_name="X-Internal-Auth")
        assert auth.header_name == "X-Internal-Auth"
        assert auth.headers() == {"X-Internal-Auth": secret}
        assert secret not in repr(auth)
        assert SidecarAuth(secret).header_name == DEFAULT_SIDECAR_HEADER
        with pytest.raises(AIConfigurationError, match="header"):
            SidecarAuth(secret, header_name="Bad Header")

    def test_from_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        with pytest.raises(AIConfigurationError, match="required"):
            SidecarAuth.from_env()
        secret = secrets.token_urlsafe(32)
        monkeypatch.setenv("PAPITA_AI_SIDECAR_SECRET", secret)
        assert SidecarAuth.from_env().verify(secret)
