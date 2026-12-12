"""Client protocol, Lua script runner and small conversion helpers shared by the stores."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import timedelta
from typing import Any, Protocol

from redis.exceptions import NoScriptError, RedisError

__all__ = ["LuaScript", "RedisClient", "RedisError", "as_text", "to_milliseconds"]


class RedisClient(Protocol):
    """The subset of the synchronous ``redis.Redis`` API the stores rely on.

    ``redis.Redis`` (with or without ``decode_responses``) and ``fakeredis.FakeRedis``
    satisfy it. Everything stateful goes through Lua so each operation is atomic.
    """

    def get(self, name: str, /) -> Any:
        """Return the value at ``name`` or ``None``."""
        ...

    def set(self, name: str, value: str | bytes, /, *, ex: int | None = None, nx: bool = False) -> Any:
        """Set ``name`` to ``value`` with an optional TTL in seconds."""
        ...

    def eval(self, script: str, numkeys: int, /, *keys_and_args: str) -> Any:
        """Run a Lua script (also caches it server-side)."""
        ...

    def evalsha(self, sha: str, numkeys: int, /, *keys_and_args: str) -> Any:
        """Run a cached Lua script by SHA1."""
        ...


class LuaScript:
    """A Lua script executed with EVALSHA, falling back to EVAL when not yet cached.

    Every key the script touches directly is passed in ``KEYS`` except where a store
    documents otherwise (see the Redis Cluster note in :mod:`papita.redis`).
    """

    def __init__(self, source: str) -> None:
        self.source = source
        self.sha = hashlib.sha1(source.encode("utf-8"), usedforsecurity=False).hexdigest()

    def __call__(self, client: RedisClient, keys: Sequence[str], args: Sequence[str | int] = ()) -> Any:
        """Run the script against ``client``."""
        argv = [*keys, *(str(arg) for arg in args)]
        try:
            return client.evalsha(self.sha, len(keys), *argv)
        except NoScriptError:
            return client.eval(self.source, len(keys), *argv)


def as_text(value: object) -> str | None:
    """Decode a Redis reply (``bytes`` unless ``decode_responses=True``) to ``str``."""
    if value is None:
        return None
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return str(value)


def to_milliseconds(value: timedelta | int, *, name: str) -> int:
    """Convert a duration (``timedelta`` or whole seconds) to positive milliseconds."""
    millis = int(value.total_seconds() * 1000) if isinstance(value, timedelta) else int(value) * 1000
    if millis <= 0:
        raise ValueError(f"{name} must be positive")
    return millis
