"""Thin Hatchet integration (extra ``hatchet``; ``hatchet_sdk`` is imported lazily).

Adds what every service otherwise re-implements: settings with a secret token and no host
defaults, a validated per-tenant concurrency key, and invalid-input errors that are marked
non-retryable without leaking input values into the orchestrator's error text.

Nothing here connects: the SDK client is created on first use of :attr:`HatchetAdapter.client`.
"""

from __future__ import annotations

import functools
import inspect
import ipaddress
import re
from collections.abc import Callable, Iterable
from datetime import timedelta
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from papita.core._optional import require
from papita.core.settings import require_secret
from papita.jobs.errors import InvalidJobInputError

TENANT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
TASK_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
_FIELD_PATTERN = re.compile(r"^[a-z_][a-z0-9_]{0,63}$")
_NAMESPACE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
_JWT_SHAPE = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")
_HOST_PORT = re.compile(r"^(?P<host>[A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\]):(?P<port>[0-9]{1,5})$")
TENANT_KEY_PREFIX = "tenant:"
MAX_RETRIES = 20


def tenant_concurrency_key(tenant_id: str) -> str:
    """Concurrency group key for one tenant: ``"tenant:<tenant_id>"``.

    It equals what :meth:`HatchetAdapter.tenant_concurrency` makes Hatchet compute from the
    task input, so it can be used in logs, rate-limit keys and tests.

    Raises:
        InvalidJobInputError: ``tenant_id`` is not 1-64 characters of ``[A-Za-z0-9._-]``
            starting with an alphanumeric.
    """
    if not isinstance(tenant_id, str) or not TENANT_ID_PATTERN.fullmatch(tenant_id):
        raise InvalidJobInputError("tenant_id must be 1-64 characters of [A-Za-z0-9._-]")
    return f"{TENANT_KEY_PREFIX}{tenant_id}"


class TenantJobInput(BaseModel):
    """Base for task inputs scoped to one tenant (use as ``input_validator``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str

    @field_validator("tenant_id")
    @classmethod
    def _tenant_id(cls, value: str) -> str:
        tenant_concurrency_key(value)
        return value


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


class HatchetSettings(BaseSettings):
    """Connection settings (env prefix ``PAPITA_HATCHET_``).

    There are no host defaults: unless ``host_port`` / ``server_url`` are set, the SDK reads
    the addresses embedded in the token, so a missing value can never silently point at a
    development endpoint.
    """

    model_config = SettingsConfigDict(env_prefix="PAPITA_HATCHET_", env_file=None, extra="ignore")

    token: SecretStr
    host_port: str | None = None
    server_url: str | None = None
    namespace: str = ""
    tls_strategy: Literal["tls", "mtls", "none"] = "tls"
    worker_slots: int = Field(default=4, ge=1, le=1000)

    @field_validator("token")
    @classmethod
    def _token(cls, value: SecretStr) -> SecretStr:
        require_secret(value, name="hatchet token", min_length=32)
        if not _JWT_SHAPE.fullmatch(value.get_secret_value()):
            raise ValueError("hatchet token must be a JWT")
        return value

    @field_validator("host_port")
    @classmethod
    def _host_port(cls, value: str | None) -> str | None:
        if value is None:
            return None
        match = _HOST_PORT.fullmatch(value)
        if match is None or not 1 <= int(match["port"]) <= 65535:
            raise ValueError("host_port must be host:port")
        return value

    @field_validator("server_url")
    @classmethod
    def _server_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parts = urlsplit(value)
        host = parts.hostname or ""
        if parts.scheme != "https" and not (parts.scheme == "http" and _is_loopback(host)):
            raise ValueError("server_url must use https")
        if not host or parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("server_url must not contain userinfo, query or fragment")
        return value.rstrip("/")

    @field_validator("namespace")
    @classmethod
    def _namespace(cls, value: str) -> str:
        if value and not _NAMESPACE_PATTERN.fullmatch(value):
            raise ValueError("namespace must be lower-case [a-z0-9_-]")
        return value

    @model_validator(mode="after")
    def _plaintext_only_on_loopback(self) -> HatchetSettings:
        if self.tls_strategy == "none":
            match = _HOST_PORT.fullmatch(self.host_port or "")
            if match is None or not _is_loopback(match["host"]):
                raise ValueError("tls_strategy 'none' requires an explicit loopback host_port")
        return self

    def client_config_kwargs(self) -> dict[str, Any]:
        """Keyword arguments for ``hatchet_sdk.ClientConfig`` (contains the raw token)."""
        kwargs: dict[str, Any] = {"token": self.token.get_secret_value(), "namespace": self.namespace}
        if self.host_port is not None:
            kwargs["host_port"] = self.host_port
        if self.server_url is not None:
            kwargs["server_url"] = self.server_url
        if self.tls_strategy != "tls":
            kwargs["tls_config"] = {"strategy": self.tls_strategy}
        return kwargs


def _invalid_input_message(exc: Exception) -> str:
    """Client-safe text: pydantic messages embed input values, so only the count is kept."""
    if isinstance(exc, ValidationError):
        return f"invalid job input: {exc.error_count()} validation error(s)"
    if isinstance(exc, InvalidJobInputError):
        return f"invalid job input: {exc.public_message}"
    return "invalid job input"


def non_retryable_on_invalid_input(
    fn: Callable[..., Any],
    *,
    to_exception: Callable[[str], BaseException],
) -> Callable[..., Any]:
    """Wrap a task so invalid input raises ``to_exception(message)`` (sync or async ``fn``).

    :class:`InvalidJobInputError` and :class:`pydantic.ValidationError` are converted; the
    original exception is dropped (``from None``) because its text can contain input values.
    """
    invalid = (InvalidJobInputError, ValidationError)

    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            message: str | None = None
            try:
                return await fn(*args, **kwargs)
            except invalid as exc:
                message = _invalid_input_message(exc)
            raise to_exception(message) from None

        return async_wrapper

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        message: str | None = None
        try:
            return fn(*args, **kwargs)
        except invalid as exc:
            message = _invalid_input_message(exc)
        raise to_exception(message) from None

    return wrapper


class HatchetAdapter:
    """Builds Hatchet tasks, concurrency rules and workers with the platform defaults.

    Args:
        settings: Used to create the SDK client lazily; not needed when ``client`` is given.
        client: An existing ``hatchet_sdk.Hatchet`` (or a test double).
        sdk: The ``hatchet_sdk`` module (injectable for tests); imported lazily by default.

    Raises:
        papita.core._optional.MissingExtraError: ``hatchet_sdk`` is not installed.
    """

    def __init__(
        self,
        settings: HatchetSettings | None = None,
        *,
        client: Any | None = None,
        sdk: Any | None = None,
    ) -> None:
        if settings is None and client is None:
            raise ValueError("pass settings or an existing client")
        self._sdk = sdk if sdk is not None else require("hatchet_sdk", extra="hatchet")
        self._settings = settings
        self._client = client

    @property
    def sdk(self) -> Any:
        """The ``hatchet_sdk`` module in use."""
        return self._sdk

    @property
    def client(self) -> Any:
        """The SDK client, created from the settings on first access."""
        if self._client is None:
            if self._settings is None:
                raise RuntimeError("no Hatchet client or settings configured")
            config = self._sdk.ClientConfig(**self._settings.client_config_kwargs())
            self._client = self._sdk.Hatchet(config=config)
        return self._client

    def non_retryable(self, message: str) -> BaseException:
        """An exception that tells Hatchet not to retry the run."""
        exc: BaseException = self._sdk.NonRetryableException(message)
        return exc

    def tenant_concurrency(
        self,
        *,
        max_runs: int = 1,
        strategy: str = "GROUP_ROUND_ROBIN",
        field: str = "tenant_id",
    ) -> Any:
        """A ``ConcurrencyExpression`` grouping runs by ``"tenant:" + input.<field>``.

        ``GROUP_ROUND_ROBIN`` queues excess runs fairly across tenants, so one noisy tenant
        cannot starve the others.
        """
        if not _FIELD_PATTERN.fullmatch(field):
            raise ValueError("field must be a lower-case identifier")
        if isinstance(max_runs, bool) or not isinstance(max_runs, int) or max_runs < 1:
            raise ValueError("max_runs must be a positive integer")
        try:
            limit_strategy = self._sdk.ConcurrencyLimitStrategy[strategy]
        except KeyError as exc:
            raise ValueError(f"unknown concurrency strategy {strategy!r}") from exc
        return self._sdk.ConcurrencyExpression(
            expression=f'"{TENANT_KEY_PREFIX}" + input.{field}',
            max_runs=max_runs,
            limit_strategy=limit_strategy,
        )

    def task(
        self,
        fn: Callable[..., Any],
        *,
        name: str,
        input_model: type[BaseModel],
        retries: int = 0,
        execution_timeout: timedelta = timedelta(minutes=1),
        schedule_timeout: timedelta = timedelta(minutes=5),
        concurrency: Any | None = None,
        **options: Any,
    ) -> Any:
        """Register ``fn(input, ctx)`` as a standalone task and return the SDK object.

        ``fn`` is wrapped with :func:`non_retryable_on_invalid_input`; extra ``options`` are
        passed to ``Hatchet.task`` unchanged (e.g. ``on_crons``, ``backoff_factor``).
        """
        if not TASK_NAME_PATTERN.fullmatch(name):
            raise ValueError("task name must match [a-z][a-z0-9_-]{0,62}")
        if not (isinstance(input_model, type) and issubclass(input_model, BaseModel)):
            raise TypeError("input_model must be a pydantic model class")
        if isinstance(retries, bool) or not isinstance(retries, int) or not 0 <= retries <= MAX_RETRIES:
            raise ValueError(f"retries must be between 0 and {MAX_RETRIES}")
        if execution_timeout <= timedelta(0) or schedule_timeout <= timedelta(0):
            raise ValueError("timeouts must be positive")
        decorator = self.client.task(
            name=name,
            input_validator=input_model,
            retries=retries,
            execution_timeout=execution_timeout,
            schedule_timeout=schedule_timeout,
            concurrency=concurrency,
            **options,
        )
        return decorator(non_retryable_on_invalid_input(fn, to_exception=self.non_retryable))

    def worker(self, name: str, tasks: Iterable[Any], *, slots: int | None = None) -> Any:
        """Create (not start) a worker serving ``tasks``; ``slots`` defaults to the settings."""
        if not TASK_NAME_PATTERN.fullmatch(name):
            raise ValueError("worker name must match [a-z][a-z0-9_-]{0,62}")
        workflows = list(tasks)
        if not workflows:
            raise ValueError("a worker needs at least one task")
        if slots is None and self._settings is not None:
            slots = self._settings.worker_slots
        return self.client.worker(name, slots=slots, workflows=workflows)
