"""Named registry of AI adapters, usually built from :class:`~papita.ai.settings.AISettings`.

Adapters are constructed lazily on first :meth:`AdapterRegistry.get`, so DNS resolution
and SSRF validation of an adapter's ``base_url`` happen when it is first used. A
construction failure is raised to the caller and not cached; the next ``get`` retries.
"""

from __future__ import annotations

import asyncio
import socket
import threading
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from papita.ai.errors import AdapterNotFoundError, AIConfigurationError
from papita.ai.guard import Resolver
from papita.ai.models import AIAdapter
from papita.ai.retry import RetryPolicy
from papita.ai.settings import AdapterSettings, AISettings
from papita.core._optional import require

if TYPE_CHECKING:
    import httpx

type AdapterFactory = Callable[[], AIAdapter]


class AdapterRegistry:
    """Thread-safe, lazily-instantiating registry of :class:`~papita.ai.models.AIAdapter`.

    Args:
        default: Name returned by :attr:`default`. When unset and exactly one adapter
            is registered, that adapter is the default.
    """

    def __init__(self, *, default: str | None = None) -> None:
        self._lock = threading.Lock()
        self._factories: dict[str, AdapterFactory] = {}
        self._instances: dict[str, AIAdapter] = {}
        self._default = default

    @classmethod
    def from_settings(
        cls,
        settings: AISettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: Resolver = socket.getaddrinfo,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> AdapterRegistry:
        """Register one lazy factory per configured adapter.

        Args:
            settings: Adapter definitions.
            transport: Optional inner ``httpx.AsyncBaseTransport`` shared by every
                adapter (tests pass ``httpx.MockTransport``).
            resolver: ``getaddrinfo``-compatible resolver used for SSRF validation.
            sleep: Async sleep used between retries.
        """
        registry = cls(default=settings.default_adapter)
        for entry in settings.adapters:
            registry.register_factory(
                entry.name,
                _settings_factory(entry, transport=transport, resolver=resolver, sleep=sleep),
            )
        return registry

    def register_factory(self, name: str, factory: AdapterFactory, *, replace: bool = False) -> None:
        """Register a zero-argument factory building the adapter named ``name``."""
        if not callable(factory):
            raise AIConfigurationError("factory must be callable")
        with self._lock:
            if name in self._factories and not replace:
                raise AIConfigurationError(f"adapter {name!r} is already registered")
            self._factories[name] = factory
            self._instances.pop(name, None)

    def register(self, adapter: AIAdapter, *, replace: bool = False) -> None:
        """Register an already-built adapter under its :attr:`~AIAdapter.name`."""
        if not isinstance(adapter, AIAdapter):
            raise AIConfigurationError("adapter does not implement AIAdapter")
        with self._lock:
            if adapter.name in self._factories and not replace:
                raise AIConfigurationError(f"adapter {adapter.name!r} is already registered")
            self._factories[adapter.name] = lambda: adapter
            self._instances[adapter.name] = adapter

    def names(self) -> list[str]:
        """Sorted names of registered adapters."""
        with self._lock:
            return sorted(self._factories)

    @property
    def default_name(self) -> str:
        """Name of the default adapter.

        Raises:
            AdapterNotFoundError: No default configured and not exactly one adapter.
        """
        with self._lock:
            if self._default is not None:
                return self._default
            if len(self._factories) == 1:
                return next(iter(self._factories))
        raise AdapterNotFoundError("no default AI adapter is configured")

    @property
    def default(self) -> AIAdapter:
        """The default adapter (see :attr:`default_name`)."""
        return self.get(self.default_name)

    def get(self, name: str) -> AIAdapter:
        """Return the adapter named ``name``, building it on first use.

        Raises:
            AdapterNotFoundError: Unknown name.
            AIConfigurationError: The adapter configuration is invalid.
            UnsafeURLError: The adapter ``base_url`` failed SSRF validation.
        """
        with self._lock:
            instance = self._instances.get(name)
            if instance is not None:
                return instance
            factory = self._factories.get(name)
            if factory is None:
                raise AdapterNotFoundError(f"no AI adapter named {name!r}")
            instance = factory()
            if not isinstance(instance, AIAdapter):
                raise AIConfigurationError(f"factory for {name!r} did not return an AIAdapter")
            self._instances[name] = instance
            return instance

    async def aclose(self) -> None:
        """Close every adapter built so far."""
        with self._lock:
            instances = list(self._instances.values())
            self._instances.clear()
        for instance in instances:
            await instance.aclose()


def _settings_factory(
    entry: AdapterSettings,
    *,
    transport: httpx.AsyncBaseTransport | None,
    resolver: Resolver,
    sleep: Callable[[float], Awaitable[None]],
) -> AdapterFactory:
    def build() -> AIAdapter:
        require("httpx", extra="ai")
        from papita.ai.adapters import (  # noqa: PLC0415 - httpx-backed adapters load only when used
            OllamaAdapter,
            OpenAICompatibleAdapter,
        )

        options: dict[str, Any] = {
            "name": entry.name,
            "allowed_hosts": entry.allowed_hosts,
            "allow_private": entry.allow_private,
            "allow_loopback": entry.allow_loopback,
            "allow_http": entry.allow_http,
            "resolver": resolver,
            "retry": RetryPolicy(max_attempts=entry.max_attempts),
            "sleep": sleep,
        }
        if entry.provider == "ollama":
            return OllamaAdapter(entry.base_url, entry.model, entry.timeout, transport, **options)
        return OpenAICompatibleAdapter(
            entry.base_url, entry.model, entry.api_key, entry.timeout, transport, **options
        )

    return build
