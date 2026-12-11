from __future__ import annotations

import base64
import enum
import json
import os
import secrets
import sys
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from papita.core._optional import MissingExtraError
from papita.jobs import (
    HatchetAdapter,
    HatchetSettings,
    InvalidJobInputError,
    TenantJobInput,
    non_retryable_on_invalid_input,
    tenant_concurrency_key,
)


def _b64(data: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


def _token(**claims: str) -> str:
    """JWT-shaped token generated at runtime (never signed, never sent anywhere)."""
    body = {
        "sub": "tenant-a",
        "server_url": "https://hatchet.example.com",
        "grpc_broadcast_address": "hatchet.example.com:443",
        **claims,
    }
    return f"{_b64({'alg': 'none', 'typ': 'JWT'})}.{_b64(body)}.{secrets.token_urlsafe(32)}"


class FakeNonRetryable(Exception):
    pass


class FakeStrategy(enum.Enum):
    GROUP_ROUND_ROBIN = "GROUP_ROUND_ROBIN"
    CANCEL_NEWEST = "CANCEL_NEWEST"


class FakeHatchet:
    def __init__(self, config: Any = None) -> None:
        self.config = config
        self.registered: list[tuple[dict[str, Any], Any]] = []

    def task(self, **options: Any) -> Any:
        def decorator(fn: Any) -> Any:
            self.registered.append((options, fn))
            return SimpleNamespace(fn=fn, options=options)

        return decorator

    def worker(self, name: str, slots: int | None = None, workflows: list[Any] | None = None) -> Any:
        return SimpleNamespace(name=name, slots=slots, workflows=workflows)


def _fake_sdk() -> SimpleNamespace:
    return SimpleNamespace(
        Hatchet=FakeHatchet,
        ClientConfig=SimpleNamespace,
        ConcurrencyExpression=SimpleNamespace,
        ConcurrencyLimitStrategy=FakeStrategy,
        NonRetryableException=FakeNonRetryable,
    )


class Payload(TenantJobInput):
    count: int


class TestTenantKey:
    def test_valid(self) -> None:
        assert tenant_concurrency_key("tenant-a") == "tenant:tenant-a"
        assert tenant_concurrency_key("A1._-") == "tenant:A1._-"

    @pytest.mark.parametrize("bad", ["", "-lead", "a" * 65, "has space", "a/b", "x\n", 7, None])
    def test_invalid(self, bad: Any) -> None:
        with pytest.raises(InvalidJobInputError) as info:
            tenant_concurrency_key(bad)
        assert info.value.code == "INVALID_JOB_INPUT"
        assert isinstance(info.value, ValueError)

    def test_input_model_validates_tenant(self) -> None:
        assert Payload(tenant_id="tenant-a", count=1).tenant_id == "tenant-a"
        with pytest.raises(ValidationError):
            Payload(tenant_id="bad tenant", count=1)
        with pytest.raises(ValidationError):
            Payload(tenant_id="tenant-a", count=1, extra="x")  # type: ignore[call-arg]


class TestSettings:
    def test_from_env_and_secret_handling(self, monkeypatch: pytest.MonkeyPatch) -> None:
        token = _token()
        monkeypatch.setenv("PAPITA_HATCHET_TOKEN", token)
        monkeypatch.setenv("PAPITA_HATCHET_NAMESPACE", "acme")
        settings = HatchetSettings()  # type: ignore[call-arg]
        assert settings.namespace == "acme"
        assert token not in repr(settings)
        assert token not in str(settings.model_dump())
        assert settings.client_config_kwargs() == {"token": token, "namespace": "acme"}

    def test_token_required_and_validated(self) -> None:
        with pytest.raises(ValidationError):
            HatchetSettings()  # type: ignore[call-arg]
        with pytest.raises(ValidationError):
            HatchetSettings(token="short.jwt.x")  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            HatchetSettings(token=secrets.token_urlsafe(48).replace(".", ""))  # type: ignore[arg-type]

    def test_no_host_defaults(self) -> None:
        settings = HatchetSettings(token=_token())  # type: ignore[arg-type]
        assert settings.host_port is None
        assert settings.server_url is None
        kwargs = settings.client_config_kwargs()
        assert "host_port" not in kwargs
        assert "server_url" not in kwargs

    def test_explicit_addresses(self) -> None:
        settings = HatchetSettings(
            token=_token(),  # type: ignore[arg-type]
            host_port="hatchet.example.internal:7077",
            server_url="https://hatchet.example.internal/",
            tls_strategy="mtls",
        )
        kwargs = settings.client_config_kwargs()
        assert kwargs["host_port"] == "hatchet.example.internal:7077"
        assert kwargs["server_url"] == "https://hatchet.example.internal"
        assert kwargs["tls_config"] == {"strategy": "mtls"}

    @pytest.mark.parametrize(
        "overrides",
        [
            {"host_port": "no-port"},
            {"host_port": "host:99999"},
            {"server_url": "http://hatchet.example.com"},
            {"server_url": "https://user:pw@hatchet.example.com"},
            {"server_url": "https://hatchet.example.com/?q=1"},
            {"namespace": "Bad Space"},
            {"tls_strategy": "none"},
            {"tls_strategy": "none", "host_port": "hatchet.example.com:7077"},
            {"worker_slots": 0},
        ],
    )
    def test_rejects_unsafe_values(self, overrides: dict[str, Any]) -> None:
        with pytest.raises(ValidationError):
            HatchetSettings(token=_token(), **overrides)  # type: ignore[arg-type]

    @pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
    def test_plaintext_allowed_on_loopback(self, host: str) -> None:
        settings = HatchetSettings(
            token=_token(),  # type: ignore[arg-type]
            host_port=f"{host}:7077",
            server_url="http://localhost:8888",
            tls_strategy="none",
        )
        assert settings.client_config_kwargs()["tls_config"] == {"strategy": "none"}

    def test_kwargs_fit_real_client_config(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sdk = pytest.importorskip("hatchet_sdk")
        for key in [k for k in os.environ if k.startswith("HATCHET_CLIENT_")]:
            monkeypatch.delenv(key)
        settings = HatchetSettings(
            token=_token(), namespace="acme", host_port="hatchet.example.internal:7077"
        )  # type: ignore[arg-type]
        config = sdk.ClientConfig(**settings.client_config_kwargs())
        assert config.host_port == "hatchet.example.internal:7077"
        assert config.server_url == "https://hatchet.example.com"
        assert config.tenant_id == "tenant-a"
        assert config.namespace == "acme_"


class TestNonRetryableWrapper:
    def test_sync_conversion_hides_input_values(self) -> None:
        marker = secrets.token_hex(8)

        def task(payload: dict[str, Any], ctx: Any) -> int:
            Payload.model_validate({"tenant_id": "tenant-a", "count": marker})
            return 1

        wrapped = non_retryable_on_invalid_input(task, to_exception=FakeNonRetryable)
        with pytest.raises(FakeNonRetryable) as info:
            wrapped({}, None)
        assert str(info.value) == "invalid job input: 1 validation error(s)"
        assert marker not in str(info.value)
        assert info.value.__cause__ is None
        assert info.value.__suppress_context__ is True
        assert wrapped.__name__ == "task"

    def test_invalid_job_input_and_passthrough(self) -> None:
        def task(kind: str) -> str:
            if kind == "invalid":
                raise InvalidJobInputError("unknown report type")
            if kind == "boom":
                raise ConnectionError("transient")
            return kind

        wrapped = non_retryable_on_invalid_input(task, to_exception=FakeNonRetryable)
        assert wrapped("ok") == "ok"
        with pytest.raises(FakeNonRetryable, match="invalid job input: unknown report type"):
            wrapped("invalid")
        with pytest.raises(ConnectionError):
            wrapped("boom")

    async def test_async_conversion(self) -> None:
        async def task(fail: bool) -> str:
            if fail:
                raise InvalidJobInputError()
            return "done"

        wrapped = non_retryable_on_invalid_input(task, to_exception=FakeNonRetryable)
        assert await wrapped(False) == "done"
        with pytest.raises(FakeNonRetryable, match="The job input is invalid"):
            await wrapped(True)

    def test_message_fallback(self) -> None:
        from papita.jobs.hatchet import _invalid_input_message

        assert _invalid_input_message(RuntimeError("x")) == "invalid job input"


class TestAdapter:
    def test_requires_settings_or_client(self) -> None:
        with pytest.raises(ValueError):
            HatchetAdapter(sdk=_fake_sdk())

    def test_missing_extra(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setitem(sys.modules, "hatchet_sdk", None)
        with pytest.raises(MissingExtraError, match=r"papita-platform\[hatchet\]"):
            HatchetAdapter(client=FakeHatchet())

    def test_client_is_built_lazily_from_settings(self) -> None:
        token = _token()
        sdk = _fake_sdk()
        adapter = HatchetAdapter(HatchetSettings(token=token), sdk=sdk)  # type: ignore[arg-type]
        assert adapter._client is None
        assert adapter.sdk is sdk
        client = adapter.client
        assert isinstance(client, FakeHatchet)
        assert client.config.token == token
        assert adapter.client is client

    def test_client_without_settings_is_an_error(self) -> None:
        adapter = HatchetAdapter(client=FakeHatchet(), sdk=_fake_sdk())
        adapter._client = None
        with pytest.raises(RuntimeError):
            _ = adapter.client

    def test_tenant_concurrency(self) -> None:
        adapter = HatchetAdapter(client=FakeHatchet(), sdk=_fake_sdk())
        expr = adapter.tenant_concurrency(max_runs=2)
        assert expr.expression == '"tenant:" + input.tenant_id'
        assert expr.max_runs == 2
        assert expr.limit_strategy is FakeStrategy.GROUP_ROUND_ROBIN
        custom = adapter.tenant_concurrency(strategy="CANCEL_NEWEST", field="org_id")
        assert custom.expression == '"tenant:" + input.org_id'
        with pytest.raises(ValueError):
            adapter.tenant_concurrency(field="input.x || true")
        with pytest.raises(ValueError):
            adapter.tenant_concurrency(max_runs=0)
        with pytest.raises(ValueError):
            adapter.tenant_concurrency(max_runs=True)
        with pytest.raises(ValueError):
            adapter.tenant_concurrency(strategy="NOPE")

    def test_task_registration(self) -> None:
        client = FakeHatchet()
        adapter = HatchetAdapter(client=client, sdk=_fake_sdk())

        def process(payload: Payload, ctx: Any) -> dict[str, int]:
            if payload.count < 0:
                raise InvalidJobInputError("count must be >= 0")
            return {"count": payload.count}

        registered = adapter.task(
            process,
            name="process-items",
            input_model=Payload,
            retries=3,
            concurrency=adapter.tenant_concurrency(),
            on_crons=["0 * * * *"],
        )
        options, fn = client.registered[0]
        assert options["name"] == "process-items"
        assert options["input_validator"] is Payload
        assert options["retries"] == 3
        assert options["execution_timeout"] == timedelta(minutes=1)
        assert options["schedule_timeout"] == timedelta(minutes=5)
        assert options["on_crons"] == ["0 * * * *"]
        assert registered.fn is fn
        assert fn(Payload(tenant_id="tenant-a", count=2), None) == {"count": 2}
        with pytest.raises(FakeNonRetryable):
            fn(Payload(tenant_id="tenant-a", count=-1), None)

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"name": "Bad Name"},
            {"input_model": dict},
            {"retries": -1},
            {"retries": 21},
            {"retries": True},
            {"execution_timeout": timedelta(0)},
            {"schedule_timeout": timedelta(seconds=-1)},
        ],
    )
    def test_task_validation(self, kwargs: dict[str, Any]) -> None:
        adapter = HatchetAdapter(client=FakeHatchet(), sdk=_fake_sdk())
        options: dict[str, Any] = {"name": "ok-task", "input_model": Payload, **kwargs}
        with pytest.raises((ValueError, TypeError)):
            adapter.task(lambda payload, ctx: None, **options)

    def test_worker(self) -> None:
        settings = HatchetSettings(token=_token(), worker_slots=7)  # type: ignore[arg-type]
        adapter = HatchetAdapter(settings, client=FakeHatchet(), sdk=_fake_sdk())
        worker = adapter.worker("jobs-worker", ["task-a"])
        assert (worker.name, worker.slots, worker.workflows) == ("jobs-worker", 7, ["task-a"])
        assert adapter.worker("jobs-worker", iter(["t"]), slots=2).slots == 2
        bare = HatchetAdapter(client=FakeHatchet(), sdk=_fake_sdk())
        assert bare.worker("w", ["t"]).slots is None
        with pytest.raises(ValueError):
            adapter.worker("Bad Name", ["t"])
        with pytest.raises(ValueError):
            adapter.worker("jobs-worker", [])

    def test_real_sdk_objects_without_connecting(self) -> None:
        sdk = pytest.importorskip("hatchet_sdk")
        adapter = HatchetAdapter(client=FakeHatchet())
        assert adapter.sdk is sdk
        expr = adapter.tenant_concurrency(max_runs=3)
        assert isinstance(expr, sdk.ConcurrencyExpression)
        assert expr.limit_strategy is sdk.ConcurrencyLimitStrategy.GROUP_ROUND_ROBIN
        exc = adapter.non_retryable("invalid job input")
        assert isinstance(exc, sdk.NonRetryableException)
