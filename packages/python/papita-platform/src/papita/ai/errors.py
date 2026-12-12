"""Errors raised by the AI integration layer.

Provider errors subclass :class:`~papita.core.errors.ServiceUnavailableError` with
``expose=False`` so the web layer renders a generic 503 and never echoes provider
details (which may include prompt fragments) to clients.
"""

from __future__ import annotations

from papita.core.errors import ServiceUnavailableError


class AIError(Exception):
    """Marker base for every error raised by :mod:`papita.ai`."""


class UnsafeURLError(AIError, ValueError):
    """An outbound URL failed SSRF validation (scheme, host, port or resolved address)."""


class AIConfigurationError(AIError, ValueError):
    """Invalid adapter, registry or sidecar configuration."""


class AdapterNotFoundError(AIConfigurationError, LookupError):
    """No adapter is registered under the requested name (or no default is configured)."""


class AIRequestError(AIError, ValueError):
    """The request is invalid before it is sent (empty, too large, bad role)."""


class AIProviderError(ServiceUnavailableError, AIError):
    """The AI provider failed or answered unexpectedly.

    Attributes:
        status_code: Upstream HTTP status, when there was one.
        retryable: Whether :class:`~papita.ai.retry.RetryPolicy` may retry it.
        retry_after: Seconds requested by the provider's ``Retry-After`` header.
    """

    code = "AI_PROVIDER_ERROR"
    default_message = "The AI provider is temporarily unavailable."

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = False,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message, expose=False)
        self.status_code = status_code
        self.retryable = retryable
        self.retry_after = retry_after


class AITimeoutError(AIProviderError):
    """The provider did not answer within the configured timeout (retryable)."""

    def __init__(self, message: str = "AI provider request timed out") -> None:
        super().__init__(message, retryable=True)


class AIResponseFormatError(AIProviderError):
    """The provider answered with an unparseable or oversized body (not retryable)."""

    def __init__(self, message: str = "AI provider returned an invalid response") -> None:
        super().__init__(message, retryable=False)
