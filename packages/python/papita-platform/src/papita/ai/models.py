"""Provider-neutral request/response types and the adapter protocol.

Message contents and response text are excluded from ``repr`` so they do not end up in
logs or tracebacks by accident.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

from papita.ai.errors import AIRequestError

type Role = Literal["system", "user", "assistant"]
_ROLES: frozenset[str] = frozenset({"system", "user", "assistant"})


@dataclass(frozen=True, slots=True)
class AIMessage:
    """One chat message."""

    role: Role
    content: str = field(repr=False)

    def __post_init__(self) -> None:
        if self.role not in _ROLES:
            raise AIRequestError(f"unsupported message role {self.role!r}")
        if not isinstance(self.content, str):
            raise AIRequestError("message content must be a string")


@dataclass(frozen=True, slots=True)
class AIRequest:
    """A chat-completion request.

    Attributes:
        messages: Conversation, oldest first; at least one message.
        model: Overrides the adapter's configured model for this call.
        temperature: Sampling temperature in ``[0, 2]``.
        max_tokens: Upper bound on generated tokens.
    """

    messages: Sequence[AIMessage]
    model: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "messages", tuple(self.messages))
        if not self.messages:
            raise AIRequestError("at least one message is required")
        if not all(isinstance(m, AIMessage) for m in self.messages):
            raise AIRequestError("messages must be AIMessage instances")
        if self.temperature is not None and not 0.0 <= self.temperature <= 2.0:
            raise AIRequestError("temperature must be within [0, 2]")
        if self.max_tokens is not None and not 1 <= self.max_tokens <= 1_000_000:
            raise AIRequestError("max_tokens must be within [1, 1000000]")
        if self.model is not None and not self.model.strip():
            raise AIRequestError("model must not be blank")

    @classmethod
    def from_prompt(
        cls,
        prompt: str,
        *,
        system: str | None = None,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AIRequest:
        """Build a request from a user prompt and an optional system prompt."""
        messages = [AIMessage("system", system)] if system else []
        messages.append(AIMessage("user", prompt))
        return cls(messages, model=model, temperature=temperature, max_tokens=max_tokens)

    @property
    def total_chars(self) -> int:
        """Total characters across all message contents."""
        return sum(len(m.content) for m in self.messages)


@dataclass(frozen=True, slots=True)
class AIUsage:
    """Token accounting reported by the provider, when available."""

    prompt_tokens: int | None = None
    completion_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class AIResponse:
    """Normalised completion. Treat ``text`` as untrusted, advisory output."""

    text: str = field(repr=False)
    model: str
    adapter: str
    finish_reason: str | None = None
    usage: AIUsage | None = None
    latency_ms: int | None = None


@runtime_checkable
class AIAdapter(Protocol):
    """Contract for chat-completion adapters. Calls happen only when invoked."""

    @property
    def name(self) -> str:
        """Registry name of this adapter instance."""
        ...

    @property
    def model(self) -> str:
        """Default model used when the request does not override it."""
        ...

    async def complete(self, request: AIRequest) -> AIResponse:
        """Return one completion for ``request``."""
        ...

    async def health(self) -> bool:
        """Cheap reachability probe; never raises."""
        ...

    async def aclose(self) -> None:
        """Release network resources."""
        ...


@runtime_checkable
class StreamingAIAdapter(AIAdapter, Protocol):
    """Optional extension of :class:`AIAdapter` for streaming text deltas."""

    def stream(self, request: AIRequest) -> AsyncIterator[str]:
        """Yield incremental response text chunks for ``request``."""
        ...
