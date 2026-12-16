from __future__ import annotations

import asyncio
import gzip
import json
import logging
import secrets
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from papita.ai import (
    AIAdapter,
    AIConfigurationError,
    AIMessage,
    AIProviderError,
    AIRequest,
    AIRequestError,
    AIResponseFormatError,
    AITimeoutError,
    AnthropicAdapter,
    GeminiAdapter,
    OllamaAdapter,
    OpenAICompatibleAdapter,
    RetryPolicy,
    StreamingAIAdapter,
    UnsafeURLError,
)

type Handler = Callable[[httpx.Request], httpx.Response]


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def chat_ok(content: str = "suggested answer", **extra: Any) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "served-model",
            "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 3},
            **extra,
        },
    )


def openai(handler: Handler, resolver: Any, **kwargs: Any) -> OpenAICompatibleAdapter:
    kwargs.setdefault("allow_private", True)
    kwargs.setdefault("sleep", Sleeps())
    kwargs.setdefault("retry", RetryPolicy(random=lambda: 0.5))
    return OpenAICompatibleAdapter(
        kwargs.pop("base_url", "https://api.example.com/v1/"),
        kwargs.pop("model", "base-model"),
        kwargs.pop("api_key", None),
        kwargs.pop("timeout", 5.0),
        httpx.MockTransport(handler),
        resolver=resolver,
        **kwargs,
    )


class TestOpenAICompatible:
    async def test_complete_pins_and_authenticates(
        self, resolver: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        key = SecretStr(secrets.token_urlsafe(32))
        prompt = "summarise " + secrets.token_hex(8)
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return chat_ok()

        caplog.set_level(logging.DEBUG)
        adapter = openai(handler, resolver, api_key=key)
        request = AIRequest.from_prompt(prompt, system="be brief", temperature=0.2, max_tokens=64)
        response = await adapter.complete(request)
        await adapter.aclose()

        assert isinstance(adapter, AIAdapter)
        (sent,) = seen
        assert sent.method == "POST"
        assert sent.url.host == "192.0.2.10"
        assert sent.url.path == "/v1/chat/completions"
        assert sent.headers["Host"] == "api.example.com"
        assert sent.headers["Authorization"] == f"Bearer {key.get_secret_value()}"
        body = json.loads(sent.content)
        assert body == {
            "model": "base-model",
            "messages": [{"role": "system", "content": "be brief"}, {"role": "user", "content": prompt}],
            "stream": False,
            "temperature": 0.2,
            "max_tokens": 64,
        }
        assert response.text == "suggested answer"
        assert response.model == "served-model"
        assert response.adapter == "openai"
        assert response.finish_reason == "stop"
        assert response.usage is not None and response.usage.prompt_tokens == 11
        assert response.latency_ms is not None
        assert prompt not in caplog.text
        assert key.get_secret_value() not in caplog.text
        assert "suggested answer" not in repr(response)
        assert key.get_secret_value() not in repr(adapter)

    async def test_model_override_and_minimal_payload(self, resolver: Any) -> None:
        seen: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"message": {"content": "x"}}], "usage": "n/a"})

        adapter = openai(handler, resolver)
        response = await adapter.complete(AIRequest.from_prompt("hi", model="other-model"))
        assert seen[0] == {
            "model": "other-model",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": False,
        }
        assert response.model == "other-model"
        assert response.usage is None
        assert response.finish_reason is None
        assert "Authorization" not in str(seen)

    async def test_429_honours_retry_after(self, resolver: Any) -> None:
        responses = iter([httpx.Response(429, headers={"Retry-After": "3"}), chat_ok()])
        sleeps = Sleeps()
        adapter = openai(lambda request: next(responses), resolver, sleep=sleeps)
        assert (await adapter.complete(AIRequest.from_prompt("hi"))).text == "suggested answer"
        assert sleeps.calls == [3.0]

    async def test_5xx_exhausts_and_hides_body(self, resolver: Any) -> None:
        prompt = "private " + secrets.token_hex(6)
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(502, text=f"upstream echoed: {prompt}")

        adapter = openai(handler, resolver)
        with pytest.raises(AIProviderError) as info:
            await adapter.complete(AIRequest.from_prompt(prompt))
        assert calls == 3
        assert info.value.status_code == 502
        assert info.value.retryable
        assert prompt not in str(info.value)
        assert info.value.public_message == AIProviderError.default_message

    @pytest.mark.parametrize(
        ("status", "match"),
        [(401, "credentials"), (403, "credentials"), (400, "HTTP 400"), (302, "HTTP 302")],
    )
    async def test_permanent_errors_are_not_retried(self, resolver: Any, status: int, match: str) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(status, headers={"Location": "https://other.example.com/"})

        with pytest.raises(AIProviderError, match=match):
            await openai(handler, resolver).complete(AIRequest.from_prompt("hi"))
        assert calls == 1

    @pytest.mark.parametrize(
        "payload",
        [
            b"not json",
            b"[]",
            b'{"choices": []}',
            b'{"choices": [{"message": {"content": null}}]}',
            b'{"choices": ["x"]}',
        ],
    )
    async def test_malformed_responses(self, resolver: Any, payload: bytes) -> None:
        adapter = openai(lambda request: httpx.Response(200, content=payload), resolver)
        with pytest.raises(AIResponseFormatError):
            await adapter.complete(AIRequest.from_prompt("hi"))

    async def test_oversized_response(self, resolver: Any) -> None:
        adapter = openai(lambda request: chat_ok("y" * 5000), resolver, max_response_bytes=1000)
        with pytest.raises(AIResponseFormatError, match="too large"):
            await adapter.complete(AIRequest.from_prompt("hi"))

    async def test_oversized_stream_without_length(self, resolver: Any) -> None:
        async def stream() -> Any:
            for _ in range(10):
                yield b"z" * 200

        adapter = openai(
            lambda request: httpx.Response(200, content=stream()), resolver, max_response_bytes=1000
        )
        with pytest.raises(AIResponseFormatError, match="too large"):
            await adapter.complete(AIRequest.from_prompt("hi"))

    async def test_requests_identity_encoding(self, resolver: Any) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return chat_ok()

        adapter = openai(handler, resolver)
        await adapter.complete(AIRequest.from_prompt("hi"))
        await adapter.health()
        assert [r.headers["Accept-Encoding"] for r in seen] == ["identity", "identity"]

    @pytest.mark.parametrize("encoding", ["gzip", "deflate", "br", "GZIP "])
    async def test_compressed_bodies_are_refused_before_decoding(self, resolver: Any, encoding: str) -> None:
        bomb = gzip.compress(b"{" + b" " * 2_000_000 + b"}")
        calls = 0

        async def stream() -> Any:
            yield bomb

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(200, content=stream(), headers={"Content-Encoding": encoding})

        adapter = openai(handler, resolver, max_response_bytes=len(bomb) + 10)
        with pytest.raises(AIResponseFormatError, match="content encoding"):
            await adapter.complete(AIRequest.from_prompt("hi"))
        assert calls == 1

    async def test_identity_encoding_is_accepted(self, resolver: Any) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            response = chat_ok()
            response.headers["Content-Encoding"] = "identity"
            return response

        assert (
            await openai(handler, resolver).complete(AIRequest.from_prompt("hi"))
        ).text == "suggested answer"

    async def test_decoding_error_maps_to_format_error(self, resolver: Any) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            raise httpx.DecodingError("broken body", request=request)

        with pytest.raises(AIResponseFormatError) as info:
            await openai(handler, resolver).complete(AIRequest.from_prompt("hi"))
        assert calls == 1
        assert "broken body" not in str(info.value)

    async def test_other_httpx_errors_map_to_provider_error(self, resolver: Any) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            raise httpx.TooManyRedirects("detail-must-not-leak", request=request)

        with pytest.raises(AIProviderError, match="TooManyRedirects") as info:
            await openai(handler, resolver).complete(AIRequest.from_prompt("hi"))
        assert calls == 1
        assert not info.value.retryable
        assert "detail-must-not-leak" not in str(info.value)

    async def test_transport_timeout_maps_and_retries(self, resolver: Any) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            raise httpx.ReadTimeout("slow", request=request)

        sleeps = Sleeps()
        with pytest.raises(AITimeoutError):
            await openai(handler, resolver, sleep=sleeps).complete(AIRequest.from_prompt("hi"))
        assert calls == 3
        assert len(sleeps.calls) == 2

    async def test_deadline_applies_per_attempt(self, resolver: Any) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(5)
            return chat_ok()  # pragma: no cover - cancelled by the deadline

        adapter = openai(handler, resolver, timeout=0.05, retry=RetryPolicy(max_attempts=1))
        with pytest.raises(AITimeoutError):
            await adapter.complete(AIRequest.from_prompt("hi"))

    async def test_connect_error_is_retryable_provider_error(self, resolver: Any) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        with pytest.raises(AIProviderError, match="connection failed") as info:
            await openai(handler, resolver, retry=RetryPolicy(max_attempts=1)).complete(
                AIRequest.from_prompt("hi")
            )
        assert info.value.retryable

    async def test_rebinding_on_revalidation_is_refused_without_retry(self, make_resolver: Any) -> None:
        resolve = make_resolver({"api.example.com": [["192.0.2.10"], ["127.0.0.1"]]})
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return chat_ok()

        adapter = openai(handler, resolve, pin_ttl=1e-9)
        with pytest.raises(UnsafeURLError, match="loopback"):
            await adapter.complete(AIRequest.from_prompt("hi"))
        assert calls == 0
        assert len(resolve.calls) == 2

    async def test_request_validation(self, resolver: Any) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return chat_ok()

        adapter = openai(handler, resolver, max_prompt_chars=10)
        with pytest.raises(AIRequestError, match="size limit"):
            await adapter.complete(AIRequest.from_prompt("x" * 11))
        with pytest.raises(AIRequestError):
            await adapter.complete("hi")  # type: ignore[arg-type]
        assert calls == 0

    async def test_health(self, resolver: Any) -> None:
        paths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            return httpx.Response(200, json={"data": []})

        assert await openai(handler, resolver).health() is True
        assert paths == ["/v1/models"]
        assert await openai(lambda r: httpx.Response(503), resolver).health() is False

        def boom(request: httpx.Request) -> httpx.Response:
            raise RuntimeError("unexpected")

        assert await openai(boom, resolver).health() is False

    async def test_other_hosts_are_unreachable_through_the_client(self, resolver: Any) -> None:
        adapter = openai(lambda r: chat_ok(), resolver)
        with pytest.raises(UnsafeURLError):
            await adapter._client.get("https://llm.example.internal/")


class TestConstruction:
    def test_ssrf_validation_at_construction(self, make_resolver: Any) -> None:
        loopback = make_resolver({"api.example.com": ["127.0.0.1"]})
        with pytest.raises(UnsafeURLError, match="loopback"):
            openai(lambda r: chat_ok(), loopback)
        private = make_resolver({"api.example.com": ["10.0.0.5"]})  # papita: allow-secret (SSRF vector)
        with pytest.raises(UnsafeURLError, match="private"):
            openai(lambda r: chat_ok(), private, allow_private=False)
        with pytest.raises(UnsafeURLError, match="https"):
            openai(lambda r: chat_ok(), loopback, base_url="http://api.example.com/v1")

    def test_explicit_allowlist(self, resolver: Any) -> None:
        with pytest.raises(UnsafeURLError, match="allowlist"):
            openai(lambda r: chat_ok(), resolver, allowed_hosts=["other.example.com"])
        adapter = openai(lambda r: chat_ok(), resolver, allowed_hosts=["*.example.com"])
        assert adapter.target.host == "api.example.com"

    @pytest.mark.parametrize(
        ("kwargs", "match"),
        [
            ({"base_url": " "}, "base_url is required"),
            ({"base_url": "https://api.example.com/v1?x=1"}, "query"),
            ({"base_url": "https://api.example.com:notaport/v1"}, "port is invalid"),
            ({"model": " "}, "model"),
            ({"timeout": 0}, "timeout"),
            ({"timeout": 601}, "timeout"),
            ({"name": "Bad Name"}, "adapter name"),
            ({"max_response_bytes": 0}, "size limits"),
            ({"api_key": "plain-string-key"}, "SecretStr"),
            ({"api_key": SecretStr("has space")}, "whitespace"),
            ({"api_key": SecretStr("")}, "non-empty"),
        ],
    )
    def test_invalid_configuration(self, resolver: Any, kwargs: dict[str, Any], match: str) -> None:
        with pytest.raises(AIConfigurationError, match=match):
            openai(lambda r: chat_ok(), resolver, **kwargs)

    def test_api_key_requires_https_unless_loopback(self, make_resolver: Any) -> None:
        key = SecretStr(secrets.token_urlsafe(32))
        private = make_resolver({"llm.example.internal": ["10.1.2.3"]})  # papita: allow-secret (SSRF vector)
        with pytest.raises(AIConfigurationError, match="https"):
            openai(
                lambda r: chat_ok(),
                private,
                base_url="http://llm.example.internal/v1",
                allow_http=True,
                api_key=key,
            )
        local = make_resolver({"localhost": ["127.0.0.1"]})
        adapter = openai(
            lambda r: chat_ok(),
            local,
            base_url="http://localhost:8000/v1",
            allow_http=True,
            allow_loopback=True,
            api_key=key,
        )
        assert adapter.target.port == 8000

    async def test_api_key_rule_is_rechecked_after_re_resolution(self, make_resolver: Any) -> None:
        key = SecretStr(secrets.token_urlsafe(32))
        private = "10.1.2.3"  # papita: allow-secret (private-range SSRF test vector)
        rebinding = make_resolver({"localhost": [["127.0.0.1"], ["127.0.0.1", private]]})
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return chat_ok()

        adapter = openai(
            handler,
            rebinding,
            base_url="http://localhost:8000/v1",
            allow_http=True,
            allow_loopback=True,
            api_key=key,
            pin_ttl=1e-9,
        )
        with pytest.raises(UnsafeURLError, match="api_key requires https"):
            await adapter.complete(AIRequest.from_prompt("hi"))
        with pytest.raises(UnsafeURLError, match="api_key requires https"):
            await adapter.complete(AIRequest.from_prompt("hi"))
        assert seen == []

    async def test_keyless_plain_http_may_rotate_to_private(self, make_resolver: Any) -> None:
        private = "10.1.2.3"  # papita: allow-secret (private-range SSRF test vector)
        rotating = make_resolver({"localhost": [["127.0.0.1"], [private]]})
        adapter = openai(
            lambda r: chat_ok(),
            rotating,
            base_url="http://localhost:8000/v1",
            allow_http=True,
            allow_loopback=True,
            pin_ttl=1e-9,
        )
        assert (await adapter.complete(AIRequest.from_prompt("hi"))).text == "suggested answer"

    def test_repr_has_no_secrets(self, resolver: Any) -> None:
        key = SecretStr(secrets.token_urlsafe(32))
        adapter = openai(lambda r: chat_ok(), resolver, api_key=key, name="hosted")
        assert (
            repr(adapter)
            == "OpenAICompatibleAdapter(name='hosted', model='base-model', host='api.example.com')"
        )
        assert adapter.name == "hosted"
        assert adapter.model == "base-model"


class TestOllama:
    def make(self, handler: Handler, make_resolver: Any, **kwargs: Any) -> OllamaAdapter:
        return OllamaAdapter(
            "http://localhost:11434",
            "local-model",
            5.0,
            httpx.MockTransport(handler),
            allow_http=True,
            allow_loopback=True,
            resolver=make_resolver({"localhost": ["127.0.0.1"]}),
            sleep=Sleeps(),
            **kwargs,
        )

    async def test_complete(self, make_resolver: Any) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(
                200,
                json={
                    "model": "local-model",
                    "message": {"role": "assistant", "content": "ok"},
                    "done_reason": "stop",
                    "prompt_eval_count": 5,
                    "eval_count": 2,
                },
            )

        adapter = self.make(handler, make_resolver)
        response = await adapter.complete(AIRequest.from_prompt("hi", temperature=0.0, max_tokens=8))
        await adapter.aclose()
        (sent,) = seen
        assert str(sent.url) == "http://127.0.0.1:11434/api/chat"
        assert sent.headers["Host"] == "localhost:11434"
        assert "Authorization" not in sent.headers
        assert json.loads(sent.content) == {
            "model": "local-model",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": False,
            "options": {"temperature": 0.0, "num_predict": 8},
        }
        assert (response.text, response.adapter, response.finish_reason) == ("ok", "ollama", "stop")
        assert response.usage is not None and response.usage.completion_tokens == 2

    async def test_plain_request_and_bad_body(self, make_resolver: Any) -> None:
        seen: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"message": {"content": 3}})

        with pytest.raises(AIResponseFormatError):
            await self.make(handler, make_resolver, retry=RetryPolicy(max_attempts=1)).complete(
                AIRequest.from_prompt("hi")
            )
        assert "options" not in seen[0]

    async def test_health_path(self, make_resolver: Any) -> None:
        paths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            return httpx.Response(200, json={"models": []})

        assert await self.make(handler, make_resolver).health()
        assert paths == ["/api/tags"]

    def test_loopback_requires_opt_in(self, make_resolver: Any) -> None:
        with pytest.raises(UnsafeURLError):
            OllamaAdapter(
                "http://localhost:11434",
                "local-model",
                allow_http=True,
                resolver=make_resolver({"localhost": ["127.0.0.1"]}),
            )

    async def test_stream_ndjson(self, make_resolver: Any) -> None:
        async def stream() -> Any:
            yield b'{"message": {"content": "ol"}}\n'
            yield b'{"message": {"content": "la"}, "done": false}\n'
            yield b'{"message": {"content": ""}, "done": true}\n'

        adapter = self.make(lambda r: httpx.Response(200, content=stream()), make_resolver)
        assert isinstance(adapter, StreamingAIAdapter)
        chunks = [c async for c in adapter.stream(AIRequest.from_prompt("hi"))]
        assert chunks == ["ol", "la"]


class TestStreamingOpenAI:
    async def test_stream_sse_retries_only_before_first_chunk(self, resolver: Any) -> None:
        async def ok_stream() -> Any:
            yield b'data: {"choices": [{"delta": {"content": "hi "}}]}\n\n'
            yield b'data: {"choices": []}\n\n'
            yield b'data: {"choices": [{"delta": {"content": "there"}}]}\n\n'
            yield b"data: [DONE]\n\n"

        responses = iter([httpx.Response(503), httpx.Response(200, content=ok_stream())])
        sleeps = Sleeps()
        adapter = openai(lambda r: next(responses), resolver, sleep=sleeps)
        chunks = [c async for c in adapter.stream(AIRequest.from_prompt("hi"))]
        assert chunks == ["hi ", "there"]
        assert len(sleeps.calls) == 1

    async def test_stream_does_not_retry_after_yielding(self, resolver: Any) -> None:
        async def broken_stream() -> Any:
            yield b'data: {"choices": [{"delta": {"content": "partial"}}]}\n\n'
            yield b"data: {not json\n\n"

        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(200, content=broken_stream())

        adapter = openai(handler, resolver)
        out: list[str] = []

        async def drain() -> None:
            async for chunk in adapter.stream(AIRequest.from_prompt("hi")):
                out.append(chunk)

        with pytest.raises(AIResponseFormatError):
            await drain()
        assert out == ["partial"]
        assert calls == 1

    async def test_stream_rejects_oversized_and_compressed(self, resolver: Any) -> None:
        async def big_stream() -> Any:
            yield b'data: {"choices": [{"delta": {"content": "' + b"x" * 200 + b'"}}]}\n\n'

        adapter = openai(lambda r: httpx.Response(200, content=big_stream()), resolver, max_response_bytes=50)
        with pytest.raises(AIResponseFormatError, match="too large"):
            _ = [c async for c in adapter.stream(AIRequest.from_prompt("hi"))]

        no_newline_big = openai(
            lambda r: httpx.Response(200, content=b"data: " + b"y" * 200),
            resolver,
            max_response_bytes=50,
        )
        with pytest.raises(AIResponseFormatError, match="too large"):
            _ = [c async for c in no_newline_big.stream(AIRequest.from_prompt("hi"))]

        compressed_body = gzip.compress(b'data: {"choices": [{"delta": {"content": "x"}}]}\n\n')
        compressed = openai(
            lambda r: httpx.Response(200, content=compressed_body, headers={"Content-Encoding": "gzip"}),
            resolver,
        )
        with pytest.raises(AIResponseFormatError, match="content encoding"):
            _ = [c async for c in compressed.stream(AIRequest.from_prompt("hi"))]


class TestAnthropic:
    def make(self, handler: Handler, resolver: Any, **kwargs: Any) -> AnthropicAdapter:
        key = kwargs.pop("api_key", SecretStr(secrets.token_urlsafe(32)))
        return AnthropicAdapter(
            kwargs.pop("base_url", "https://api.example.com"),
            kwargs.pop("model", "claude-sonnet-4"),
            key,
            kwargs.pop("timeout", 5.0),
            httpx.MockTransport(handler),
            allow_private=True,
            resolver=resolver,
            sleep=Sleeps(),
            **kwargs,
        )

    async def test_complete_and_health(self, resolver: Any) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            if request.method == "GET":
                return httpx.Response(200, json={"data": []})
            return httpx.Response(
                200,
                json={
                    "model": "claude-sonnet-4",
                    "stop_reason": "end_turn",
                    "content": [
                        {"type": "text", "text": "hello "},
                        {"type": "text", "text": "world"},
                    ],
                    "usage": {"input_tokens": 12, "output_tokens": 4},
                },
            )

        key = SecretStr(secrets.token_urlsafe(32))
        adapter = self.make(handler, resolver, api_key=key)
        assert isinstance(adapter, StreamingAIAdapter)
        res = await adapter.complete(AIRequest.from_prompt("hi", system="be brief", temperature=0.1))
        assert await adapter.health() is True
        await adapter.aclose()

        chat_req, health_req = seen
        assert chat_req.url.path == "/v1/messages"
        assert health_req.url.path == "/v1/models"
        assert chat_req.headers["x-api-key"] == key.get_secret_value()
        assert chat_req.headers["anthropic-version"] == "2023-06-01"
        assert "Authorization" not in chat_req.headers
        assert json.loads(chat_req.content) == {
            "model": "claude-sonnet-4",
            "max_tokens": 1024,
            "messages": [{"role": "user", "content": "hi"}],
            "stream": False,
            "system": "be brief",
            "temperature": 0.1,
        }
        assert (res.text, res.adapter, res.finish_reason) == ("hello world", "anthropic", "end_turn")
        assert res.usage is not None and (res.usage.prompt_tokens, res.usage.completion_tokens) == (12, 4)

    async def test_stream_and_error_events(self, resolver: Any) -> None:
        async def sse() -> Any:
            yield b'event: message_start\ndata: {"type": "message_start"}\n\n'
            yield b'data: {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "hi"}}\n\n'
            yield b'data: {"type": "message_stop"}\n\n'

        adapter = self.make(lambda r: httpx.Response(200, content=sse()), resolver)
        assert [c async for c in adapter.stream(AIRequest.from_prompt("hi"))] == ["hi"]

        err_adapter = self.make(
            lambda r: httpx.Response(
                200, content=b'data: {"type": "error", "error": {"message": "secret"}}\n\n'
            ),
            resolver,
            retry=RetryPolicy(max_attempts=1),
        )
        with pytest.raises(AIProviderError) as info:
            _ = [c async for c in err_adapter.stream(AIRequest.from_prompt("hi"))]
        assert "secret" not in str(info.value)

    async def test_requires_key_and_non_system_message(self, resolver: Any) -> None:
        with pytest.raises(AIConfigurationError, match="api_key is required"):
            AnthropicAdapter(
                "https://api.example.com", "claude-sonnet-4", None, resolver=resolver, allow_private=True
            )
        adapter = self.make(lambda r: httpx.Response(200, json={}), resolver)
        with pytest.raises(AIRequestError, match="user or assistant"):
            await adapter.complete(AIRequest([AIMessage("system", "only system")]))


class TestGemini:
    def make(self, handler: Handler, resolver: Any, **kwargs: Any) -> GeminiAdapter:
        key = kwargs.pop("api_key", SecretStr(secrets.token_urlsafe(32)))
        return GeminiAdapter(
            kwargs.pop("base_url", "https://api.example.com"),
            kwargs.pop("model", "gemini-2.5-flash"),
            key,
            kwargs.pop("timeout", 5.0),
            httpx.MockTransport(handler),
            allow_private=True,
            resolver=resolver,
            sleep=Sleeps(),
            **kwargs,
        )

    async def test_complete_maps_roles_and_keeps_key_in_header(self, resolver: Any) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(
                200,
                json={
                    "modelVersion": "gemini-2.5-flash-001",
                    "candidates": [
                        {
                            "content": {"parts": [{"text": "part1"}, {"text": "part2"}]},
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 3},
                },
            )

        key = SecretStr(secrets.token_urlsafe(32))
        adapter = self.make(handler, resolver, api_key=key)
        req = AIRequest(
            [AIMessage("system", "sys"), AIMessage("user", "q1"), AIMessage("assistant", "a1")],
            temperature=0.5,
            max_tokens=128,
        )
        res = await adapter.complete(req)
        await adapter.aclose()

        (sent,) = seen
        assert sent.url.path == "/v1beta/models/gemini-2.5-flash:generateContent"
        assert sent.url.query == b""
        assert sent.headers["x-goog-api-key"] == key.get_secret_value()
        assert json.loads(sent.content) == {
            "system_instruction": {"parts": [{"text": "sys"}]},
            "contents": [
                {"role": "user", "parts": [{"text": "q1"}]},
                {"role": "model", "parts": [{"text": "a1"}]},
            ],
            "generationConfig": {"temperature": 0.5, "maxOutputTokens": 128},
        }
        assert (res.text, res.model, res.finish_reason) == ("part1part2", "gemini-2.5-flash-001", "STOP")
        assert res.usage is not None and (res.usage.prompt_tokens, res.usage.completion_tokens) == (7, 3)

    async def test_stream_and_model_segment_validation(self, resolver: Any) -> None:
        seen: list[httpx.Request] = []

        async def sse() -> Any:
            yield b'data: {"candidates": [{"content": {"parts": [{"text": "gem"}]}}]}\n\n'

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, content=sse())

        adapter = self.make(handler, resolver)
        chunks = [c async for c in adapter.stream(AIRequest.from_prompt("hi"))]
        assert chunks == ["gem"]
        assert seen[0].url.path == "/v1beta/models/gemini-2.5-flash:streamGenerateContent"
        assert seen[0].url.query == b"alt=sse"
        with pytest.raises(AIRequestError, match="model must match"):
            await adapter.complete(AIRequest.from_prompt("hi", model="../other"))

    async def test_mid_stream_errors_and_early_close(self, resolver: Any) -> None:
        closed = False

        async def openai_err() -> Any:
            yield b'data: {"error": {"message": "server overload"}}\n\n'

        def openai_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=openai_err())

        openai_adapter = openai(openai_handler, resolver, retry=RetryPolicy(max_attempts=1))
        with pytest.raises(AIProviderError, match="stream returned an error"):
            _ = [c async for c in openai_adapter.stream(AIRequest.from_prompt("hi"))]
        await openai_adapter.aclose()

        gemini_adapter = self.make(openai_handler, resolver)
        with pytest.raises(AIProviderError, match="stream returned an error"):
            _ = [c async for c in gemini_adapter.stream(AIRequest.from_prompt("hi"))]
        await gemini_adapter.aclose()

        async def anthropic_str_err() -> Any:
            yield b'data: {"type": "error", "error": "boom"}\n\n'

        anthropic_adapter = AnthropicAdapter(
            "https://api.example.com",
            "claude-sonnet",
            SecretStr(secrets.token_urlsafe(32)),
            allow_private=True,
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=anthropic_str_err())),
            resolver=resolver,
            retry=RetryPolicy(max_attempts=1),
        )
        with pytest.raises(AIProviderError, match="stream returned an error"):
            _ = [c async for c in anthropic_adapter.stream(AIRequest.from_prompt("hi"))]
        await anthropic_adapter.aclose()

        class TrackingStream(httpx.AsyncByteStream):
            async def __aiter__(self) -> Any:
                yield b'{"message": {"content": "first"}}\n'
                yield b'{"error": "boom"}\n'

            async def aclose(self) -> None:
                nonlocal closed
                closed = True

        ollama = OllamaAdapter(
            "http://127.0.0.1:11434",
            "llama3",
            allow_http=True,
            allow_loopback=True,
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, stream=TrackingStream())),
            resolver=resolver,
        )
        gen = ollama.stream(AIRequest.from_prompt("hi"))
        assert await anext(gen) == "first"
        await gen.aclose()
        assert closed
        await ollama.aclose()
