"""Chat-completion adapters for OpenAI-compatible servers and Ollama (extra ``ai``).

Egress model (both adapters):

* ``base_url`` is validated when the adapter is **constructed** with
  :func:`~papita.ai.guard.build_policy`. The host allowlist defaults to exactly the
  ``base_url`` host, so the adapter can never be pointed elsewhere; https is required
  and private/loopback ranges are refused unless explicitly allowed.
* Connections are **pinned** to the validated IP addresses by
  :class:`~papita.ai.pinning.PinnedAsyncTransport` (TLS SNI and certificate checks use
  the real hostname). After ``pin_ttl`` seconds the host is re-resolved and every new
  address re-validated before use; an address that fails validation aborts the request.
  :class:`OpenAICompatibleAdapter` also re-checks on every refresh that an API key is
  only ever sent over https or to an all-loopback target.
* Redirects are not followed and environment proxies are ignored.
* Responses are requested with ``Accept-Encoding: identity`` and content-encoded
  (compressed) bodies are refused, so ``max_response_bytes`` bounds the bytes held in
  memory (no decompression bombs).

Privacy: prompts, completions and API keys are never logged and never placed in error
messages; provider error bodies are discarded (they can echo the prompt).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import socket
import time
from collections.abc import Awaitable, Callable, Collection, Mapping
from typing import Any, ClassVar
from urllib.parse import urlsplit

from pydantic import SecretStr

from papita.core._optional import require

require("httpx", extra="ai")

import httpx  # noqa: E402

from papita.ai.errors import (  # noqa: E402
    AIConfigurationError,
    AIProviderError,
    AIRequestError,
    AIResponseFormatError,
    AITimeoutError,
    UnsafeURLError,
)
from papita.ai.guard import OutboundPolicy, ResolvedTarget, Resolver, build_policy  # noqa: E402
from papita.ai.models import AIRequest, AIResponse, AIUsage  # noqa: E402
from papita.ai.pinning import DEFAULT_PIN_TTL_SECONDS, pinned_async_client  # noqa: E402
from papita.ai.retry import RetryPolicy, is_retryable_status, parse_retry_after  # noqa: E402

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
DEFAULT_MAX_PROMPT_CHARS = 200_000

_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_SAFE_LABEL = re.compile(r"[^A-Za-z0-9_.:/-]")

type Sleep = Callable[[float], Awaitable[None]]


def _label(value: str) -> str:
    return _SAFE_LABEL.sub("_", value)[:128]


def _egress_target(
    base_url: str,
    *,
    allowed_hosts: Collection[str] | None,
    allow_private: bool,
    allow_loopback: bool,
    allow_http: bool,
    resolver: Resolver,
) -> tuple[OutboundPolicy, ResolvedTarget]:
    if not isinstance(base_url, str) or not base_url.strip():
        raise AIConfigurationError("base_url is required")
    url = base_url.strip().rstrip("/")
    parts = urlsplit(url)
    if parts.query or parts.fragment:
        raise AIConfigurationError("base_url must not contain a query or fragment")
    try:
        port = parts.port
    except ValueError:
        raise AIConfigurationError("base_url port is invalid") from None
    hosts = allowed_hosts if allowed_hosts is not None else ([parts.hostname] if parts.hostname else [])
    policy = build_policy(
        allowed_hosts=hosts,
        allow_private=allow_private,
        allow_loopback=allow_loopback,
        allow_http=allow_http,
        allowed_ports=() if port is None else (port,),
        resolver=resolver,
    )
    return policy, policy.validate(url)


def _as_dict(data: object) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise AIResponseFormatError()
    return data


def _optional_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _optional_str(value: object, *, max_chars: int = 128) -> str | None:
    return value[:max_chars] if isinstance(value, str) and value else None


class _HTTPChatAdapter:
    """Shared plumbing: pinned client, bounded reads, error mapping and retries."""

    default_name: ClassVar[str] = "http"
    chat_path: ClassVar[str] = ""
    health_path: ClassVar[str] = ""

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        timeout: float,
        transport: httpx.AsyncBaseTransport | None,
        name: str | None,
        allowed_hosts: Collection[str] | None,
        allow_private: bool,
        allow_loopback: bool,
        allow_http: bool,
        resolver: Resolver,
        retry: RetryPolicy | None,
        sleep: Sleep,
        max_response_bytes: int,
        max_prompt_chars: int,
        pin_ttl: float | None,
    ) -> None:
        resolved_name = name if name is not None else self.default_name
        if not _NAME.fullmatch(resolved_name):
            raise AIConfigurationError("adapter name must be lowercase [a-z0-9_-] and start with a letter")
        if not isinstance(model, str) or not model.strip():
            raise AIConfigurationError("model is required")
        if not 0 < timeout <= 600:
            raise AIConfigurationError("timeout must be within (0, 600] seconds")
        if max_response_bytes < 1 or max_prompt_chars < 1:
            raise AIConfigurationError("size limits must be positive")
        self._name = resolved_name
        self._model = model.strip()
        self._timeout = float(timeout)
        self._retry = retry if retry is not None else RetryPolicy()
        self._sleep = sleep
        self._max_response_bytes = max_response_bytes
        self._max_prompt_chars = max_prompt_chars
        self._policy, self._target = _egress_target(
            base_url,
            allowed_hosts=allowed_hosts,
            allow_private=allow_private,
            allow_loopback=allow_loopback,
            allow_http=allow_http,
            resolver=resolver,
        )
        self._client = pinned_async_client(
            self._target,
            timeout=self._timeout,
            policy=self._policy,
            transport=transport,
            ttl=pin_ttl,
            validate_target=self._check_pinned_target,
        )

    @property
    def name(self) -> str:
        """Registry name of this adapter instance."""
        return self._name

    @property
    def model(self) -> str:
        """Default model used when the request does not override it."""
        return self._model

    @property
    def target(self) -> ResolvedTarget:
        """The validated, pinned egress target."""
        return self._target

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(name={self._name!r}, model={self._model!r}, host={self._target.host!r})"
        )

    # -- subclass hooks -----------------------------------------------------------

    def _auth_headers(self) -> dict[str, str]:
        return {}

    def _check_pinned_target(self, target: ResolvedTarget) -> None:
        """Hook run on every re-resolved target before the transport adopts it."""

    def _payload(self, request: AIRequest, model: str) -> dict[str, Any]:
        raise NotImplementedError

    def _parse(self, data: dict[str, Any], model: str) -> tuple[str, str | None, AIUsage | None, str | None]:
        raise NotImplementedError

    # -- transport ----------------------------------------------------------------

    def _url(self, path: str) -> str:
        return f"{self._target.url}{path}"

    async def _exchange(self, method: str, path: str, payload: Mapping[str, Any] | None) -> bytes:
        request = self._client.build_request(
            method,
            self._url(path),
            json=payload,
            headers={"Accept": "application/json", "Accept-Encoding": "identity", **self._auth_headers()},
        )
        try:
            async with asyncio.timeout(self._timeout):
                response = await self._client.send(request, stream=True)
                try:
                    if not response.is_success:
                        raise self._status_error(response)
                    return await self._read_bounded(response)
                finally:
                    await response.aclose()
        except (TimeoutError, httpx.TimeoutException):
            raise AITimeoutError() from None
        except httpx.TransportError as exc:
            raise AIProviderError(
                f"AI provider connection failed ({type(exc).__name__})", retryable=True
            ) from None
        except httpx.DecodingError:
            raise AIResponseFormatError() from None
        except httpx.HTTPError as exc:
            raise AIProviderError(f"AI provider request failed ({type(exc).__name__})") from None

    def _status_error(self, response: httpx.Response) -> AIProviderError:
        status = response.status_code
        if status in (401, 403):
            return AIProviderError(
                f"AI provider rejected the credentials (HTTP {status})", status_code=status
            )
        return AIProviderError(
            f"AI provider returned HTTP {status}",
            status_code=status,
            retryable=is_retryable_status(status),
            retry_after=parse_retry_after(response.headers.get("Retry-After")),
        )

    async def _read_bounded(self, response: httpx.Response) -> bytes:
        encoding = response.headers.get("Content-Encoding", "").strip().lower()
        if encoding not in ("", "identity"):
            # Decompressing first would let a small body expand past the size limit.
            raise AIResponseFormatError("AI provider response used an unsupported content encoding")
        declared = response.headers.get("Content-Length")
        if declared is not None and declared.isdigit() and int(declared) > self._max_response_bytes:
            raise AIResponseFormatError("AI provider response is too large")
        chunks: list[bytes] = []
        size = 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > self._max_response_bytes:
                raise AIResponseFormatError("AI provider response is too large")
            chunks.append(chunk)
        return b"".join(chunks)

    # -- public API ---------------------------------------------------------------

    async def complete(self, request: AIRequest) -> AIResponse:
        """Send ``request`` (with retries) and return the normalised completion.

        Raises:
            AIRequestError: The request exceeds ``max_prompt_chars``.
            AIProviderError: Transport, HTTP or response-format failure.
            UnsafeURLError: Re-resolution produced an address that fails validation.
        """
        if not isinstance(request, AIRequest):
            raise AIRequestError("request must be an AIRequest")
        if request.total_chars > self._max_prompt_chars:
            raise AIRequestError("request exceeds the configured prompt size limit")
        model = request.model.strip() if request.model else self._model
        payload = self._payload(request, model)
        started = time.monotonic()
        try:
            body = await self._retry.run(
                lambda: self._exchange("POST", self.chat_path, payload),
                sleep=self._sleep,
                label=f"{self._name}:chat",
            )
            try:
                data = _as_dict(json.loads(body))
            except ValueError:
                raise AIResponseFormatError() from None
            text, finish_reason, usage, reported_model = self._parse(data, model)
        except Exception as exc:
            logger.warning(
                "ai completion failed adapter=%s model=%s (%s)", self._name, _label(model), type(exc).__name__
            )
            raise
        latency_ms = int((time.monotonic() - started) * 1000)
        logger.info("ai completion adapter=%s model=%s latency_ms=%d", self._name, _label(model), latency_ms)
        return AIResponse(
            text=text,
            model=reported_model or model,
            adapter=self._name,
            finish_reason=finish_reason,
            usage=usage,
            latency_ms=latency_ms,
        )

    async def health(self) -> bool:
        """Single, unretried probe of the provider's model listing; never raises."""
        try:
            await self._exchange("GET", self.health_path, None)
        except Exception as exc:  # noqa: BLE001 - a health probe must never raise
            logger.info("ai health probe failed adapter=%s (%s)", self._name, type(exc).__name__)
            return False
        return True

    async def aclose(self) -> None:
        """Close the pinned HTTP client."""
        await self._client.aclose()


class OpenAICompatibleAdapter(_HTTPChatAdapter):
    """Adapter for servers implementing ``POST {base_url}/chat/completions``.

    Args:
        base_url: API root including any version prefix, e.g. ``https://llm.example.com/v1``.
        model: Default model.
        api_key: Optional bearer key. It is sent only over https, or over http to a
            loopback address; it is never logged.
        timeout: Per-attempt deadline in seconds (connect + response).
        transport: Inner httpx transport (tests pass ``httpx.MockTransport``); requests
            still go through the pinning transport.
        name: Registry name (default ``"openai"``).
        allowed_hosts: Egress allowlist; defaults to exactly the ``base_url`` host.
        allow_private: Permit private ranges (RFC 1918, ULA, CGNAT).
        allow_loopback: Permit loopback addresses.
        allow_http: Permit plain http.
        resolver: ``getaddrinfo``-compatible resolver (injectable for tests).
        retry: Retry policy (default :class:`~papita.ai.retry.RetryPolicy`).
        sleep: Async sleep used between retries (injectable for tests).
        max_response_bytes: Larger responses are refused.
        max_prompt_chars: Larger requests are refused before sending.
        pin_ttl: Seconds before the host is re-resolved and re-validated.
    """

    default_name = "openai"
    chat_path = "/chat/completions"
    health_path = "/models"

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: SecretStr | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
        *,
        name: str | None = None,
        allowed_hosts: Collection[str] | None = None,
        allow_private: bool = False,
        allow_loopback: bool = False,
        allow_http: bool = False,
        resolver: Resolver = socket.getaddrinfo,
        retry: RetryPolicy | None = None,
        sleep: Sleep = asyncio.sleep,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        max_prompt_chars: int = DEFAULT_MAX_PROMPT_CHARS,
        pin_ttl: float | None = DEFAULT_PIN_TTL_SECONDS,
    ) -> None:
        if api_key is not None and not isinstance(api_key, SecretStr):
            raise AIConfigurationError("api_key must be a pydantic SecretStr")
        if api_key is not None:
            raw = api_key.get_secret_value()
            if not raw or any(char.isspace() or ord(char) < 0x21 or ord(char) == 0x7F for char in raw):
                raise AIConfigurationError(
                    "api_key must be non-empty without whitespace or control characters"
                )
        self._api_key = api_key
        super().__init__(
            base_url,
            model,
            timeout=timeout,
            transport=transport,
            name=name,
            allowed_hosts=allowed_hosts,
            allow_private=allow_private,
            allow_loopback=allow_loopback,
            allow_http=allow_http,
            resolver=resolver,
            retry=retry,
            sleep=sleep,
            max_response_bytes=max_response_bytes,
            max_prompt_chars=max_prompt_chars,
            pin_ttl=pin_ttl,
        )
        if not self._key_transport_ok(self._target):
            raise AIConfigurationError("api_key requires https unless the target is loopback")

    def _key_transport_ok(self, target: ResolvedTarget) -> bool:
        return (
            self._api_key is None
            or target.scheme == "https"
            or all(address.is_loopback for address in target.addresses)
        )

    def _check_pinned_target(self, target: ResolvedTarget) -> None:
        """Refuse a re-resolved plain-http target that is not entirely loopback while a key is set."""
        if not self._key_transport_ok(target):
            raise UnsafeURLError("api_key requires https unless every pinned address is loopback")

    def _auth_headers(self) -> dict[str, str]:
        if self._api_key is None:
            return {}
        return {"Authorization": f"Bearer {self._api_key.get_secret_value()}"}

    def _payload(self, request: AIRequest, model: str) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
            "stream": False,
        }
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens
        return payload

    def _parse(self, data: dict[str, Any], model: str) -> tuple[str, str | None, AIUsage | None, str | None]:
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise AIResponseFormatError()
        first = _as_dict(choices[0])
        message = _as_dict(first.get("message"))
        content = message.get("content")
        if not isinstance(content, str):
            raise AIResponseFormatError()
        raw_usage = data.get("usage")
        usage = (
            AIUsage(
                prompt_tokens=_optional_int(raw_usage.get("prompt_tokens")),
                completion_tokens=_optional_int(raw_usage.get("completion_tokens")),
            )
            if isinstance(raw_usage, dict)
            else None
        )
        return content, _optional_str(first.get("finish_reason")), usage, _optional_str(data.get("model"))


class OllamaAdapter(_HTTPChatAdapter):
    """Adapter for the Ollama chat API (``POST {base_url}/api/chat``).

    Ollama usually listens on a loopback or private address over http, so callers
    opt in explicitly, e.g. ``OllamaAdapter("http://localhost:11434", "<model>",
    allow_http=True, allow_loopback=True)``. See :class:`OpenAICompatibleAdapter` for
    the remaining arguments; the default ``name`` is ``"ollama"``.
    """

    default_name = "ollama"
    chat_path = "/api/chat"
    health_path = "/api/tags"

    def __init__(
        self,
        base_url: str,
        model: str,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
        *,
        name: str | None = None,
        allowed_hosts: Collection[str] | None = None,
        allow_private: bool = False,
        allow_loopback: bool = False,
        allow_http: bool = False,
        resolver: Resolver = socket.getaddrinfo,
        retry: RetryPolicy | None = None,
        sleep: Sleep = asyncio.sleep,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        max_prompt_chars: int = DEFAULT_MAX_PROMPT_CHARS,
        pin_ttl: float | None = DEFAULT_PIN_TTL_SECONDS,
    ) -> None:
        super().__init__(
            base_url,
            model,
            timeout=timeout,
            transport=transport,
            name=name,
            allowed_hosts=allowed_hosts,
            allow_private=allow_private,
            allow_loopback=allow_loopback,
            allow_http=allow_http,
            resolver=resolver,
            retry=retry,
            sleep=sleep,
            max_response_bytes=max_response_bytes,
            max_prompt_chars=max_prompt_chars,
            pin_ttl=pin_ttl,
        )

    def _payload(self, request: AIRequest, model: str) -> dict[str, Any]:
        options: dict[str, Any] = {}
        if request.temperature is not None:
            options["temperature"] = request.temperature
        if request.max_tokens is not None:
            options["num_predict"] = request.max_tokens
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
            "stream": False,
        }
        if options:
            payload["options"] = options
        return payload

    def _parse(self, data: dict[str, Any], model: str) -> tuple[str, str | None, AIUsage | None, str | None]:
        message = _as_dict(data.get("message"))
        content = message.get("content")
        if not isinstance(content, str):
            raise AIResponseFormatError()
        usage = AIUsage(
            prompt_tokens=_optional_int(data.get("prompt_eval_count")),
            completion_tokens=_optional_int(data.get("eval_count")),
        )
        return content, _optional_str(data.get("done_reason")), usage, _optional_str(data.get("model"))
