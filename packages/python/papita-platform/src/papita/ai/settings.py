"""Pydantic settings describing the configured AI adapters.

Example environment (``PAPITA_AI_`` prefix, JSON for the list)::

    PAPITA_AI_DEFAULT_ADAPTER=local
    PAPITA_AI_ADAPTERS='[
      {"name": "local", "provider": "ollama", "base_url": "http://localhost:11434",
       "model": "<model>", "allow_http": true, "allow_loopback": true},
      {"name": "hosted", "provider": "openai_compatible",
       "base_url": "https://llm.example.com/v1", "model": "<model>", "api_key": "<secret-store>"}
    ]'

API keys should come from a secret store; they are held as :class:`~pydantic.SecretStr`.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from papita.core.settings import reject_placeholder

type ProviderKind = Literal["openai_compatible", "ollama", "anthropic", "gemini"]


class AdapterSettings(BaseModel):
    """Configuration of one named adapter.

    Attributes:
        name: Registry name (lowercase, ``[a-z0-9_-]``).
        provider: ``openai_compatible``, ``ollama``, ``anthropic``, or ``gemini``.
        base_url: Provider base URL; validated by the SSRF guard when the adapter is built.
        model: Default model name.
        api_key: Provider API key (forbidden for ``ollama``; required for ``anthropic`` and ``gemini``).
        timeout: Per-attempt deadline in seconds.
        max_attempts: Total attempts including retries.
        allowed_hosts: Egress allowlist; defaults to exactly the ``base_url`` host.
        allow_private: Permit private ranges (RFC 1918, ULA, CGNAT).
        allow_loopback: Permit loopback (local model servers).
        allow_http: Permit plain http.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    name: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    provider: ProviderKind
    base_url: str = Field(min_length=1, max_length=2048)
    model: str = Field(min_length=1, max_length=256)
    api_key: SecretStr | None = None
    timeout: float = Field(default=60.0, gt=0, le=600)
    max_attempts: int = Field(default=3, ge=1, le=10)
    allowed_hosts: tuple[str, ...] | None = None
    allow_private: bool = False
    allow_loopback: bool = False
    allow_http: bool = False

    @field_validator("api_key")
    @classmethod
    def _api_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            reject_placeholder(value.get_secret_value(), name="api_key")
        return value

    @model_validator(mode="after")
    def _provider_rules(self) -> AdapterSettings:
        if self.provider == "ollama" and self.api_key is not None:
            raise ValueError("ollama adapters do not take an api_key")
        if self.provider in {"anthropic", "gemini"} and self.api_key is None:
            raise ValueError(f"{self.provider} adapters require an api_key")
        return self


class AISettings(BaseSettings):
    """All configured adapters plus the default one.

    Attributes:
        adapters: Adapter definitions; names must be unique.
        default_adapter: Name used by :attr:`AdapterRegistry.default`; optional when
            exactly one adapter is configured.
    """

    model_config = SettingsConfigDict(
        env_prefix="PAPITA_AI_",
        env_file=None,
        extra="ignore",
        case_sensitive=False,
    )

    adapters: tuple[AdapterSettings, ...] = ()
    default_adapter: str | None = None

    @model_validator(mode="after")
    def _consistent(self) -> AISettings:
        names = [adapter.name for adapter in self.adapters]
        if len(names) != len(set(names)):
            raise ValueError("adapter names must be unique")
        if self.default_adapter is not None and self.default_adapter not in names:
            raise ValueError("default_adapter must name a configured adapter")
        return self
