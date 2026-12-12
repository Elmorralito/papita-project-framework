"""Runtime settings, read from environment variables only."""

from __future__ import annotations

from functools import lru_cache

from papita.core import PlatformSettings
from papita.core.settings import require_secret
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import SettingsConfigDict


class AppSettings(PlatformSettings):
    """Settings for Minimal App; every variable is prefixed with ``MINIMAL_APP_``."""

    model_config = SettingsConfigDict(env_prefix="MINIMAL_APP_", env_file=None, extra="ignore")

    service_name: str = Field(default="minimal-app")
    host: str = "0.0.0.0"  # noqa: S104 - container listens on every interface; the pod network restricts it
    port: int = Field(default=8000, ge=1, le=65535)
    session_secret: SecretStr

    @field_validator("session_secret")
    @classmethod
    def _session_secret(cls, value: SecretStr) -> SecretStr:
        """Refuse short, low-entropy or placeholder secrets."""
        return require_secret(value, name="session_secret")


@lru_cache(maxsize=1)
def get_settings() -> AppSettings:
    """Settings for the running process, loaded once."""
    return AppSettings()  # type: ignore[call-arg]  # required values come from the environment
