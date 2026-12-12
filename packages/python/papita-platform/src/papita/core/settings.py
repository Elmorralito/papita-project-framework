"""Settings base class and fail-closed validators.

Apps subclass :class:`PlatformSettings` and add their own fields; the guards here are
plain functions so they can be reused in any ``field_validator``.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

STRONG_PLACEHOLDER_MARKERS: tuple[str, ...] = (
    "change-me",
    "changeme",
    "change_me",
    "replace-me",
    "replace_me",
    "replaceme",
    "placeholder",
    "xxxxxxxx",
    "<",
    ">",
)
WEAK_PLACEHOLDER_PREFIXES: tuple[str, ...] = ("example", "dummy", "secret", "password", "todo", "test")


class Environment(StrEnum):
    """Deployment environment."""

    LOCAL = "local"
    CI = "ci"
    PREPROD = "preprod"
    PROD = "prod"

    @property
    def is_production(self) -> bool:
        """True for environments that serve real users."""
        return self is Environment.PROD

    @property
    def is_hardened(self) -> bool:
        """True where strict checks (TrustedHost, HSTS, secure cookies) are mandatory."""
        return self in (Environment.PREPROD, Environment.PROD)


def reject_placeholder(value: str, *, name: str) -> str:
    """Refuse values that look like template placeholders."""
    lowered = value.strip().lower()
    if not lowered:
        raise ValueError(f"{name} must not be empty")
    alnum = re.sub(r"[^a-z0-9]", "", lowered)
    if any(marker in lowered for marker in STRONG_PLACEHOLDER_MARKERS) or alnum.startswith(
        WEAK_PLACEHOLDER_PREFIXES
    ):
        raise ValueError(f"{name} looks like a placeholder; set a real value")
    return value


def require_secret(value: SecretStr | str | None, *, name: str, min_length: int = 32) -> SecretStr:
    """Require a non-placeholder secret of at least ``min_length`` characters."""
    if value is None:
        raise ValueError(f"{name} is required")
    raw = value.get_secret_value() if isinstance(value, SecretStr) else value
    if len(raw) < min_length:
        raise ValueError(f"{name} must be at least {min_length} characters")
    reject_placeholder(raw, name=name)
    if len(set(raw)) < 8:
        raise ValueError(f"{name} has too little entropy")
    return value if isinstance(value, SecretStr) else SecretStr(raw)


def https_redirect_uri(value: str, *, name: str = "redirect_uri") -> str:
    """Exact https redirect URI (http only for loopback); no userinfo, query or fragment."""
    parts = urlsplit(value)
    loopback = parts.hostname in {"localhost", "127.0.0.1", "::1"}
    if parts.scheme != "https" and not (parts.scheme == "http" and loopback):
        raise ValueError(f"{name} must use https")
    if not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError(f"{name} must be an exact URI without userinfo, query or fragment")
    return value


_DEFAULT_PORTS = {"http": 80, "https": 443}


def forbid_wildcard_origins(origins: list[str], *, name: str = "cors_origins") -> list[str]:
    """CORS origins must be explicit, serialized ``scheme://host[:port]`` values.

    Browsers send the ``Origin`` header lowercased and without a default port, so an entry
    in any other form would never match and is rejected.
    """
    for origin in origins:
        if "*" in origin:
            raise ValueError(f"{name} must not contain wildcards")
        parts = urlsplit(origin)
        try:
            port = parts.port
        except ValueError:
            port = 0
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or "@" in parts.netloc
            or origin != f"{parts.scheme}://{parts.netloc}"
            or parts.netloc != parts.netloc.lower()
            or parts.netloc.endswith(":")
            or port == 0
            or port == _DEFAULT_PORTS[parts.scheme]
        ):
            raise ValueError(f"{name} entry '{origin}' is not an origin")
    return origins


_SERVICE_NAME = re.compile(r"^[a-z][a-z0-9-]{1,62}$")


class PlatformSettings(BaseSettings):
    """Core settings every Papita service shares.

    Environment variables use the ``PAPITA_`` prefix by default; apps may override
    ``model_config`` to change it.
    """

    model_config = SettingsConfigDict(
        env_prefix="PAPITA_",
        env_file=None,
        extra="ignore",
        case_sensitive=False,
    )

    service_name: str = Field(default="papita-service")
    environment: Environment = Environment.LOCAL
    log_level: str = "INFO"
    log_json: bool = True
    allowed_hosts: list[str] = Field(default_factory=list)
    cors_origins: list[str] = Field(default_factory=list)
    trusted_proxies: list[str] = Field(default_factory=list)
    max_body_bytes: int = Field(default=1_048_576, ge=1024, le=64 * 1_048_576)
    docs_enabled: bool = False

    @field_validator("service_name")
    @classmethod
    def _service_name(cls, value: str) -> str:
        if not _SERVICE_NAME.fullmatch(value):
            raise ValueError("service_name must be a DNS-1123 label")
        return value

    @field_validator("cors_origins")
    @classmethod
    def _cors(cls, value: list[str]) -> list[str]:
        return forbid_wildcard_origins(value)

    @field_validator("log_level")
    @classmethod
    def _log_level(cls, value: str) -> str:
        upper = value.upper()
        if upper not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("invalid log_level")
        return upper

    @model_validator(mode="after")
    def _hardened(self) -> PlatformSettings:
        if self.environment.is_hardened:
            if not self.allowed_hosts or any("*" in h for h in self.allowed_hosts):
                raise ValueError("allowed_hosts must be explicit outside local/ci")
            if self.environment.is_production and self.docs_enabled:
                raise ValueError("docs_enabled must be false in prod")
        return self

    def public_summary(self) -> dict[str, Any]:
        """Non-secret view for diagnostics endpoints and startup logs."""
        return {
            "service_name": self.service_name,
            "environment": self.environment.value,
            "docs_enabled": self.docs_enabled,
        }
