from __future__ import annotations

import json
import secrets
import socket
from typing import Any

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from papita import ai
from papita.ai import (
    AdapterNotFoundError,
    AdapterRegistry,
    AIConfigurationError,
    AIRequest,
    AIResponse,
    AISettings,
    OllamaAdapter,
    OpenAICompatibleAdapter,
    UnsafeURLError,
)


def settings_payload() -> list[dict[str, Any]]:
    return [
        {
            "name": "local",
            "provider": "ollama",
            "base_url": "http://localhost:11434",
            "model": "local-model",
            "allow_http": True,
            "allow_loopback": True,
        },
        {
            "name": "hosted",
            "provider": "openai_compatible",
            "base_url": "https://api.example.com/v1",
            "model": "hosted-model",
            "api_key": secrets.token_urlsafe(32),
            "allow_private": True,
            "max_attempts": 1,
        },
    ]


def chat_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/api/chat":
        return httpx.Response(200, json={"message": {"content": "from-ollama"}})
    return httpx.Response(200, json={"choices": [{"message": {"content": "from-openai"}}]})


class FakeAdapter:
    def __init__(self, name: str = "fake") -> None:
        self._name = name
        self.closed = False

    @property
    def name(self) -> str:
        return self._name

    @property
    def model(self) -> str:
        return "fake-model"

    async def complete(self, request: AIRequest) -> AIResponse:
        return AIResponse(text="fake", model=self.model, adapter=self._name)

    async def health(self) -> bool:
        return True

    async def aclose(self) -> None:
        self.closed = True


class TestSettings:
    def test_from_environment(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PAPITA_AI_ADAPTERS", json.dumps(settings_payload()))
        monkeypatch.setenv("PAPITA_AI_DEFAULT_ADAPTER", "hosted")
        settings = AISettings()
        assert [a.name for a in settings.adapters] == ["local", "hosted"]
        assert settings.default_adapter == "hosted"
        assert isinstance(settings.adapters[1].api_key, SecretStr)
        assert settings.adapters[1].api_key.get_secret_value() not in repr(settings)

    def test_empty_by_default(self) -> None:
        assert AISettings().adapters == ()

    @pytest.mark.parametrize(
        ("mutate", "match"),
        [
            (lambda p: p[1].update(name="local"), "unique"),
            (lambda p: p[0].update(api_key=secrets.token_urlsafe(32)), "api_key"),
            (lambda p: p[1].update(api_key="change-me-" + secrets.token_hex(8)), "placeholder"),
            (lambda p: p[0].update(name="Bad Name"), "pattern"),
            (lambda p: p[0].update(provider="cli"), "provider"),
            (lambda p: p[0].update(timeout=0), "timeout"),
        ],
    )
    def test_invalid(self, mutate: Any, match: str) -> None:
        payload = settings_payload()
        mutate(payload)
        with pytest.raises(ValidationError, match=match):
            AISettings(adapters=payload)

    def test_default_must_exist(self) -> None:
        with pytest.raises(ValidationError, match="default_adapter"):
            AISettings(adapters=settings_payload(), default_adapter="missing")


class TestRegistryFromSettings:
    async def test_lazy_build_get_and_default(self, make_resolver: Any) -> None:
        resolve = make_resolver({"localhost": ["127.0.0.1"], "api.example.com": ["192.0.2.10"]})
        settings = AISettings(adapters=settings_payload(), default_adapter="local")
        registry = AdapterRegistry.from_settings(
            settings, transport=httpx.MockTransport(chat_handler), resolver=resolve
        )
        assert resolve.calls == []
        assert registry.names() == ["hosted", "local"]
        local = registry.default
        assert isinstance(local, OllamaAdapter)
        assert registry.get("local") is local
        hosted = registry.get("hosted")
        assert isinstance(hosted, OpenAICompatibleAdapter)
        assert len(resolve.calls) == 2
        assert (await hosted.complete(AIRequest.from_prompt("hi"))).text == "from-openai"
        assert (await local.complete(AIRequest.from_prompt("hi"))).text == "from-ollama"
        await registry.aclose()

    def test_construction_failure_is_not_cached(self, make_resolver: Any) -> None:
        resolve = make_resolver({})
        settings = AISettings(adapters=settings_payload()[1:])
        registry = AdapterRegistry.from_settings(
            settings, transport=httpx.MockTransport(chat_handler), resolver=resolve
        )
        with pytest.raises(UnsafeURLError, match="could not be resolved"):
            registry.get("hosted")
        resolve.table["api.example.com"] = ["192.0.2.10"]
        assert registry.default_name == "hosted"
        assert registry.get("hosted").name == "hosted"

    def test_default_name_rules(self) -> None:
        registry = AdapterRegistry.from_settings(
            AISettings(adapters=settings_payload()), resolver=socket.getaddrinfo
        )
        with pytest.raises(AdapterNotFoundError, match="default"):
            _ = registry.default
        with pytest.raises(AdapterNotFoundError, match="missing"):
            registry.get("missing")
        assert isinstance(AdapterNotFoundError("x"), LookupError)


class TestRegistryManual:
    async def test_register_instances(self) -> None:
        registry = AdapterRegistry(default="fake")
        adapter = FakeAdapter()
        registry.register(adapter)
        assert registry.default is adapter
        with pytest.raises(AIConfigurationError, match="already registered"):
            registry.register(FakeAdapter())
        replacement = FakeAdapter()
        registry.register(replacement, replace=True)
        assert registry.get("fake") is replacement
        await registry.aclose()
        assert replacement.closed

    def test_register_validation(self) -> None:
        registry = AdapterRegistry()
        with pytest.raises(AIConfigurationError, match="AIAdapter"):
            registry.register(object())  # type: ignore[arg-type]
        with pytest.raises(AIConfigurationError, match="callable"):
            registry.register_factory("x", 3)  # type: ignore[arg-type]
        registry.register_factory("bad", object)  # type: ignore[arg-type]
        with pytest.raises(AIConfigurationError, match="did not return"):
            registry.get("bad")
        registry.register_factory("fake", FakeAdapter)
        with pytest.raises(AIConfigurationError, match="already registered"):
            registry.register_factory("fake", FakeAdapter)
        registry.register_factory("fake", lambda: FakeAdapter("fake"), replace=True)
        assert registry.get("fake").model == "fake-model"


class TestPackage:
    def test_lazy_exports(self) -> None:
        from papita.ai import adapters, pinning

        assert ai.OpenAICompatibleAdapter is adapters.OpenAICompatibleAdapter
        assert ai.PinnedTransport is pinning.PinnedTransport
        with pytest.raises(AttributeError, match="no attribute"):
            _ = ai.DoesNotExist  # type: ignore[attr-defined]

    def test_all_names_resolve(self) -> None:
        for name in ai.__all__:
            assert getattr(ai, name) is not None
