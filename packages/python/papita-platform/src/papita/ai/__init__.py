"""Provider-neutral AI integration: adapters, SSRF-safe egress, retries and advisory output.

AI output is advisory: wrap it in :class:`AdvisoryResult` and act only on the
:class:`AcceptedResult` returned by :meth:`AdvisoryResult.accept`.

The SSRF guard, models, retry policy, advisory types, sidecar auth, settings and
registry need no extra. The HTTP adapters and pinning transports need the ``ai`` extra
(``papita-platform[ai]``, httpx) and are imported lazily on first attribute access.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

from papita.ai.advisory import AcceptedResult, AdvisoryResult
from papita.ai.errors import (
    AdapterNotFoundError,
    AIConfigurationError,
    AIError,
    AIProviderError,
    AIRequestError,
    AIResponseFormatError,
    AITimeoutError,
    UnsafeURLError,
)
from papita.ai.guard import (
    OutboundPolicy,
    ResolvedTarget,
    blocked_reason,
    build_policy,
    validate_outbound_url,
)
from papita.ai.models import AIAdapter, AIMessage, AIRequest, AIResponse, AIUsage, StreamingAIAdapter
from papita.ai.registry import AdapterRegistry
from papita.ai.retry import RetryPolicy, is_retryable, is_retryable_status, parse_retry_after
from papita.ai.settings import AdapterSettings, AISettings
from papita.ai.sidecar import DEFAULT_SIDECAR_HEADER, SidecarAuth

if TYPE_CHECKING:
    from papita.ai.adapters import AnthropicAdapter, GeminiAdapter, OllamaAdapter, OpenAICompatibleAdapter
    from papita.ai.pinning import PinnedAsyncTransport, PinnedTransport, pinned_async_client

_LAZY: dict[str, str] = {
    "AnthropicAdapter": "papita.ai.adapters",
    "GeminiAdapter": "papita.ai.adapters",
    "OllamaAdapter": "papita.ai.adapters",
    "OpenAICompatibleAdapter": "papita.ai.adapters",
    "PinnedAsyncTransport": "papita.ai.pinning",
    "PinnedTransport": "papita.ai.pinning",
    "pinned_async_client": "papita.ai.pinning",
}


def __getattr__(name: str) -> Any:
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(importlib.import_module(module), name)


__all__ = [
    "DEFAULT_SIDECAR_HEADER",
    "AIAdapter",
    "AIConfigurationError",
    "AIError",
    "AIMessage",
    "AIProviderError",
    "AIRequest",
    "AIRequestError",
    "AIResponse",
    "AIResponseFormatError",
    "AISettings",
    "AITimeoutError",
    "AIUsage",
    "AcceptedResult",
    "AdapterNotFoundError",
    "AdapterRegistry",
    "AdapterSettings",
    "AdvisoryResult",
    "AnthropicAdapter",
    "GeminiAdapter",
    "OllamaAdapter",
    "OpenAICompatibleAdapter",
    "OutboundPolicy",
    "PinnedAsyncTransport",
    "PinnedTransport",
    "ResolvedTarget",
    "RetryPolicy",
    "SidecarAuth",
    "StreamingAIAdapter",
    "UnsafeURLError",
    "blocked_reason",
    "build_policy",
    "is_retryable",
    "is_retryable_status",
    "parse_retry_after",
    "pinned_async_client",
    "validate_outbound_url",
]
