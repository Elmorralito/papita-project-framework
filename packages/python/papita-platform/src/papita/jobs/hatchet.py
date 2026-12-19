"""Thin Hatchet integration (extra ``hatchet``; ``hatchet_sdk`` is imported lazily).

Adds what every service otherwise re-implements: settings with a secret token and no host
defaults (passed explicitly so ``HATCHET_CLIENT_*`` variables cannot override them), a
validated per-tenant concurrency key, and invalid input - including input that fails the
task's ``input_model`` - marked non-retryable without leaking input values into the
orchestrator's error text.

Nothing here connects: the SDK client is created on first use of :attr:`HatchetAdapter.client`.
"""

from __future__ import annotations

import base64
import functools
import inspect
import ipaddress
import json
import re
from collections.abc import Callable, Iterable, Mapping
from datetime import timedelta
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    ValidatorFunctionWrapHandler,
    WrapValidator,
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
_CLUSTER_LOCAL_PATTERN = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)*\.svc(?:\.cluster\.local)?$")
_JWT_SHAPE = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")
_HOST_PORT = re.compile(r"^(?P<host>[A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\]):(?P<port>[0-9]{1,5})$")
_CONCURRENCY_STRATEGIES = frozenset(
    {
        "CANCEL_IN_PROGRESS",
        "GROUP_ROUND_ROBIN",
        "CANCEL_NEWEST",
        "CANCEL_QUEUED_EXCEPT_NEWEST",
        "CANCEL_QUEUED_EXCEPT_OLDEST",
    }
)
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


def _is_cluster_local(host: str) -> bool:
    cleaned = host.rstrip(".").lower()
    return bool(_CLUSTER_LOCAL_PATTERN.fullmatch(cleaned))


def _validate_host_port(value: str) -> str:
    match = _HOST_PORT.fullmatch(value)
    if match is None or not 1 <= int(match["port"]) <= 65535:
        raise ValueError("host_port must be host:port")
    return value


def _validate_server_url_syntax(value: str) -> str:
    parts = urlsplit(value)
    host = parts.hostname or ""
    if parts.scheme not in {"http", "https"}:
        raise ValueError("server_url must use https")
    if not host or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("server_url must not contain userinfo, query or fragment")
    return value.rstrip("/")


def _validate_server_url(value: str, *, allow_cluster_plaintext: bool = False) -> str:
    cleaned = _validate_server_url_syntax(value)
    parts = urlsplit(cleaned)
    host = parts.hostname or ""
    if parts.scheme != "https" and not (
        parts.scheme == "http"
        and (_is_loopback(host) or (allow_cluster_plaintext and _is_cluster_local(host)))
    ):
        raise ValueError("server_url must use https")
    return cleaned


def _token_addresses(token: str) -> tuple[str | None, str | None]:
    """``(server_url, grpc_broadcast_address)`` claims of a JWT (unverified, read only)."""
    try:
        claims_part = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(claims_part + "=" * (-len(claims_part) % 4)))
    except (IndexError, ValueError):
        return None, None
    if not isinstance(claims, dict):
        return None, None
    server_url, host_port = claims.get("server_url"), claims.get("grpc_broadcast_address")
    return (
        server_url if isinstance(server_url, str) and server_url else None,
        host_port if isinstance(host_port, str) and host_port else None,
    )


class HatchetSettings(BaseSettings):
    """Connection settings (env prefix ``PAPITA_HATCHET_``).

    There are no host defaults: unless ``host_port`` / ``server_url`` are set, the addresses
    embedded in the token are used (and validated like explicit values), so a missing value
    can never silently point at a development endpoint.

    :meth:`client_config_kwargs` passes every connection and TLS field explicitly, so the
    SDK's own ``HATCHET_CLIENT_*`` environment variables and ``.env`` files cannot override
    these validated settings (for example downgrading TLS or redirecting the host).
    """

    model_config = SettingsConfigDict(
        env_prefix="PAPITA_HATCHET_",
        env_file=None,
        extra="ignore",
        hide_input_in_errors=True,
    )

    token: SecretStr
    host_port: str | None = None
    server_url: str | None = None
    namespace: str = ""
    tls_strategy: Literal["tls", "mtls", "none"] = "tls"
    allow_cluster_plaintext: bool = False
    tls_root_ca_file: str | None = None
    tls_cert_file: str | None = None
    tls_key_file: str | None = None
    tls_server_name: str | None = Field(default=None, min_length=1, max_length=253)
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
        return None if value is None else _validate_host_port(value)

    @field_validator("server_url")
    @classmethod
    def _server_url(cls, value: str | None) -> str | None:
        return None if value is None else _validate_server_url_syntax(value)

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
            host = match["host"] if match is not None else ""
            allowed = _is_loopback(host) or (self.allow_cluster_plaintext and _is_cluster_local(host))
            if match is None or not allowed:
                raise ValueError(
                    "tls_strategy 'none' requires an explicit loopback host_port "
                    "(or cluster-local .svc host with allow_cluster_plaintext=True)"
                )
        if self.tls_strategy == "mtls" and not (
            self.tls_root_ca_file and self.tls_cert_file and self.tls_key_file
        ):
            raise ValueError("tls_strategy 'mtls' requires tls_root_ca_file, tls_cert_file and tls_key_file")
        self._resolved_addresses()
        return self

    def _resolved_addresses(self) -> tuple[str, str]:
        token_server_url, token_host_port = _token_addresses(self.token.get_secret_value())
        server_url = self.server_url if self.server_url is not None else token_server_url
        host_port = self.host_port if self.host_port is not None else token_host_port
        if server_url is None or host_port is None:
            raise ValueError("set host_port and server_url, or use a token that carries both addresses")
        cluster_plaintext = self.tls_strategy == "none" and self.allow_cluster_plaintext
        return _validate_host_port(host_port), _validate_server_url(
            server_url, allow_cluster_plaintext=cluster_plaintext
        )

    def client_config_kwargs(self) -> dict[str, Any]:
        """Keyword arguments for ``hatchet_sdk.ClientConfig`` (contains the raw token).

        Every address and TLS field is set explicitly (token-derived addresses when
        ``host_port`` / ``server_url`` are unset) and ``tenant_id`` is left empty so the SDK
        derives it from the token; ``HATCHET_CLIENT_*`` variables therefore cannot change
        where or how the client connects.

        Returns:
            Keyword arguments for ``ClientConfig``.
        """
        host_port, server_url = self._resolved_addresses()
        host = host_port.rsplit(":", 1)[0].strip("[]")
        return {
            "token": self.token.get_secret_value(),
            "namespace": self.namespace,
            "tenant_id": "",
            "host_port": host_port,
            "server_url": server_url,
            "tls_config": {
                "strategy": self.tls_strategy,
                "root_ca_file": self.tls_root_ca_file,
                "cert_file": self.tls_cert_file,
                "key_file": self.tls_key_file,
                "server_name": self.tls_server_name or host,
            },
        }


def _invalid_input_message(exc: Exception) -> str:
    """Client-safe text: pydantic messages embed input values, so only the count is kept."""
    if isinstance(exc, ValidationError):
        return f"invalid job input: {exc.error_count()} validation error(s)"
    if isinstance(exc, InvalidJobInputError):
        return f"invalid job input: {exc.public_message}"
    return "invalid job input"


def _coerce_input(input_model: type[BaseModel] | None, args: tuple[Any, ...]) -> tuple[Any, ...]:
    if input_model is None or not args or isinstance(args[0], input_model):
        return args
    return (input_model.model_validate(args[0]), *args[1:])


def non_retryable_on_invalid_input(
    fn: Callable[..., Any],
    *,
    to_exception: Callable[[str], BaseException],
    input_model: type[BaseModel] | None = None,
) -> Callable[..., Any]:
    """Wrap a task so invalid input raises ``to_exception(message)`` (sync or async ``fn``).

    :class:`InvalidJobInputError` and :class:`pydantic.ValidationError` are converted; the
    original exception is dropped (``from None``) because its text can contain input values.

    Args:
        fn: Task function ``fn(input, ctx, ...)``.
        to_exception: Builds the non-retryable exception from a client-safe message.
        input_model: When set, a first positional argument that is not already an instance
            is validated with it inside the wrapper, so validation errors are converted too.

    Returns:
        The wrapped function (coroutine function when ``fn`` is one).
    """
    invalid = (InvalidJobInputError, ValidationError)

    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            message: str | None = None
            try:
                return await fn(*_coerce_input(input_model, args), **kwargs)
            except invalid as exc:
                message = _invalid_input_message(exc)
            raise to_exception(message) from None

        return async_wrapper

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        message: str | None = None
        try:
            return fn(*_coerce_input(input_model, args), **kwargs)
        except invalid as exc:
            message = _invalid_input_message(exc)
        raise to_exception(message) from None

    return wrapper


def _keep_raw_on_error(value: Any, handler: ValidatorFunctionWrapHandler) -> Any:
    try:
        return handler(value)
    except ValidationError:
        return value


def deferred_input_validator(input_model: type[BaseModel]) -> Any:
    """``input_validator`` for the SDK that never raises on invalid input.

    The SDK validates run input before calling the task, which would surface a retryable
    :class:`pydantic.ValidationError` whose text embeds input values. This type validates
    and serialises exactly like ``input_model`` but hands invalid raw input through, so
    :func:`non_retryable_on_invalid_input` (with ``input_model``) rejects it inside the task.

    Args:
        input_model: The task's pydantic input model.

    Returns:
        ``Annotated[input_model, WrapValidator(...)]``.
    """
    return Annotated[input_model, WrapValidator(_keep_raw_on_error)]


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
        exc: BaseException = self._sdk.NonRetryableError(message)
        return exc

    def tenant_concurrency(
        self,
        *,
        max_runs: int = 1,
        strategy: str = "GROUP_ROUND_ROBIN",
        field: str = "tenant_id",
    ) -> Any:
        """A ``ConcurrencyStrategy`` grouping runs by ``"tenant:" + input.<field>``.

        ``GROUP_ROUND_ROBIN`` queues excess runs fairly across tenants, so one noisy tenant
        cannot starve the others.
        """
        if not _FIELD_PATTERN.fullmatch(field):
            raise ValueError("field must be a lower-case identifier")
        if isinstance(max_runs, bool) or not isinstance(max_runs, int) or max_runs < 1:
            raise ValueError("max_runs must be a positive integer")
        if strategy not in _CONCURRENCY_STRATEGIES:
            raise ValueError(f"unknown concurrency strategy {strategy!r}")
        return self._sdk.ConcurrencyStrategy(
            expression=f'"{TENANT_KEY_PREFIX}" + input.{field}',
            max_runs=max_runs,
            strategy=strategy,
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

        ``input_model`` is registered through :func:`deferred_input_validator` and enforced
        inside the :func:`non_retryable_on_invalid_input` wrapper, so invalid run input
        fails once (never retried) with a message that carries no input values. Hatchet
        therefore does not receive the model's JSON schema. Extra ``options`` are passed to
        ``Hatchet.task`` unchanged (e.g. ``on_crons``, ``backoff_factor``).

        Args:
            fn: Task function ``fn(input, ctx)`` (sync or async).
            name: Task name.
            input_model: Pydantic model of the task input.
            retries: Retry count (0-20).
            execution_timeout: Per-run execution deadline.
            schedule_timeout: Deadline for being scheduled.
            concurrency: Optional ``ConcurrencyExpression``.
            **options: Extra ``Hatchet.task`` options.

        Returns:
            The SDK's standalone task object.

        Raises:
            ValueError: Invalid name, retries or timeouts.
            TypeError: ``input_model`` is not a pydantic model class.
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
            input_validator=deferred_input_validator(input_model),
            retries=retries,
            execution_timeout=execution_timeout,
            schedule_timeout=schedule_timeout,
            concurrency=concurrency,
            **options,
        )
        return decorator(
            non_retryable_on_invalid_input(fn, to_exception=self.non_retryable, input_model=input_model)
        )

    def worker(
        self,
        name: str,
        tasks: Iterable[Any],
        *,
        slots: int | None = None,
        labels: Mapping[str, str | int] | Iterable[Any] | None = None,
    ) -> Any:
        """Create (not start) a worker serving ``tasks``; ``slots`` defaults to the settings."""
        if not TASK_NAME_PATTERN.fullmatch(name):
            raise ValueError("worker name must match [a-z][a-z0-9_-]{0,62}")
        workflows = list(tasks)
        if not workflows:
            raise ValueError("a worker needs at least one task")
        if slots is None and self._settings is not None:
            slots = self._settings.worker_slots
        kwargs: dict[str, Any] = {"slots": slots, "workflows": workflows}
        if labels is not None:
            if isinstance(labels, Mapping):
                kwargs["labels"] = [self._sdk.WorkerLabel(key=k, value=v) for k, v in labels.items()]
            else:
                kwargs["labels"] = list(labels)
        return self.client.worker(name, **kwargs)
