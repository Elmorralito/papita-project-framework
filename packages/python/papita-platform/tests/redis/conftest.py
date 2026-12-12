from __future__ import annotations

from typing import Any

import fakeredis
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from papita.redis import KeyBuilder


class FakeClock:
    """Controllable epoch clock in seconds."""

    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FailingClient:
    """A client whose every command fails like an unreachable Redis."""

    def __init__(self) -> None:
        self.calls = 0

    def _fail(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        raise RedisConnectionError("connection refused")

    get = set = eval = evalsha = _fail


class FlakyClient:
    """Wraps a working client; while ``down`` is true every command raises ``ConnectionError``."""

    def __init__(self, inner: fakeredis.FakeRedis) -> None:
        self.inner = inner
        self.down = False

    def _call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        if self.down:
            raise RedisConnectionError("connection reset")
        return getattr(self.inner, name)(*args, **kwargs)

    def get(self, *args: Any, **kwargs: Any) -> Any:
        return self._call("get", *args, **kwargs)

    def set(self, *args: Any, **kwargs: Any) -> Any:
        return self._call("set", *args, **kwargs)

    def eval(self, *args: Any, **kwargs: Any) -> Any:
        return self._call("eval", *args, **kwargs)

    def evalsha(self, *args: Any, **kwargs: Any) -> Any:
        return self._call("evalsha", *args, **kwargs)


@pytest.fixture
def client() -> fakeredis.FakeRedis:
    return fakeredis.FakeRedis(server=fakeredis.FakeServer())


@pytest.fixture
def text_client() -> fakeredis.FakeRedis:
    return fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)


@pytest.fixture
def failing() -> FailingClient:
    return FailingClient()


@pytest.fixture
def flaky(client: fakeredis.FakeRedis) -> FlakyClient:
    return FlakyClient(client)


@pytest.fixture
def keys() -> KeyBuilder:
    return KeyBuilder("demo", "test")


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()
