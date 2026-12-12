from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

import fakeredis
import pytest

from papita.redis import KeyBuilder, VersionedCache


class Loader:
    def __init__(self, value: Any = None) -> None:
        self.value = value if value is not None else {"items": [1, 2, 3]}
        self.calls = 0

    def __call__(self) -> Any:
        self.calls += 1
        return self.value


@pytest.fixture
def cache(client: fakeredis.FakeRedis, keys: KeyBuilder) -> VersionedCache:
    return VersionedCache(client, keys, ttl=60)


class TestVersionedCache:
    def test_miss_then_hit(self, cache: VersionedCache) -> None:
        loader = Loader()
        assert cache.get_or_set("tenant-a", "widgets", "list", loader) == loader.value
        assert cache.get_or_set("tenant-a", "widgets", "list", loader) == loader.value
        assert loader.calls == 1

    def test_mapping_keys_are_canonical(self, cache: VersionedCache) -> None:
        loader = Loader()
        cache.get_or_set("tenant-a", "widgets", {"page": 1, "size": 10}, loader)
        cache.get_or_set("tenant-a", "widgets", {"size": 10, "page": 1}, loader)
        assert loader.calls == 1

    def test_string_and_mapping_keys_never_collide(self, cache: VersionedCache) -> None:
        as_text, as_mapping = Loader({"from": "text"}), Loader({"from": "mapping"})
        assert cache.get_or_set("tenant-a", "widgets", '{"page":1}', as_text) == {"from": "text"}
        assert cache.get_or_set("tenant-a", "widgets", {"page": 1}, as_mapping) == {"from": "mapping"}
        assert cache.get_or_set("tenant-a", "widgets", '{"page":1}', as_text) == {"from": "text"}
        assert (as_text.calls, as_mapping.calls) == (1, 1)

    def test_invalidate_makes_entries_unreachable(self, cache: VersionedCache) -> None:
        loader = Loader()
        before = cache.current_version("tenant-a", "widgets")
        cache.get_or_set("tenant-a", "widgets", "list", loader)
        assert cache.invalidate("tenant-a", "widgets") is True
        assert cache.current_version("tenant-a", "widgets") == (before or 0) + 1
        cache.get_or_set("tenant-a", "widgets", "list", loader)
        assert loader.calls == 2

    def test_invalidate_several_namespaces_and_isolation(self, cache: VersionedCache) -> None:
        a, b, other = Loader(), Loader(), Loader()
        cache.get_or_set("tenant-a", "widgets", "k", a)
        cache.get_or_set("tenant-a", "gadgets", "k", b)
        cache.get_or_set("tenant-b", "widgets", "k", other)
        cache.invalidate("tenant-a", "widgets", "gadgets")
        for loader, tenant, ns in ((a, "tenant-a", "widgets"), (b, "tenant-a", "gadgets")):
            cache.get_or_set(tenant, ns, "k", loader)
            assert loader.calls == 2
        cache.get_or_set("tenant-b", "widgets", "k", other)
        assert other.calls == 1

    def test_counter_starts_at_random_base_and_survives_loss(
        self, cache: VersionedCache, client: fakeredis.FakeRedis, keys: KeyBuilder
    ) -> None:
        first = cache.current_version("tenant-a", "widgets")
        assert first is not None and first > 1
        version_key = keys.tenant("tenant-a", "cache", "widgets", "version")
        assert client.pttl(version_key) > 0
        client.delete(version_key)
        assert cache.current_version("tenant-a", "widgets") != first

    def test_invalidate_initialises_missing_counter_above_zero(
        self, cache: VersionedCache, client: fakeredis.FakeRedis, keys: KeyBuilder
    ) -> None:
        cache.invalidate("tenant-a", "fresh")
        assert int(client.get(keys.tenant("tenant-a", "cache", "fresh", "version")) or 0) > 1

    def test_cached_none_is_a_hit(self, cache: VersionedCache) -> None:
        calls: list[int] = []

        def loader() -> None:
            calls.append(1)

        cache.get_or_set("tenant-a", "widgets", "none", loader)
        assert cache.get_or_set("tenant-a", "widgets", "none", loader) is None
        assert len(calls) == 1

    def test_loader_error_propagates_and_nothing_is_cached(self, cache: VersionedCache) -> None:
        def boom() -> Any:
            raise RuntimeError("loader failed")

        with pytest.raises(RuntimeError):
            cache.get_or_set("tenant-a", "widgets", "k", boom)
        loader = Loader()
        cache.get_or_set("tenant-a", "widgets", "k", loader)
        assert loader.calls == 1

    def test_per_call_ttl(self, cache: VersionedCache, client: fakeredis.FakeRedis) -> None:
        cache.get_or_set("tenant-a", "widgets", "k", Loader(), ttl=timedelta(seconds=5))
        entry = next(k for k in client.keys("*:v*") if b"version" not in k)
        assert 0 < client.ttl(entry) <= 5

    def test_corrupt_entry_falls_back_to_loader(
        self, cache: VersionedCache, client: fakeredis.FakeRedis, caplog: pytest.LogCaptureFixture
    ) -> None:
        loader = Loader()
        cache.get_or_set("tenant-a", "widgets", "k", loader)
        entry = next(k for k in client.keys("*:v*") if b"version" not in k)
        client.set(entry, b"{not json")
        with caplog.at_level(logging.WARNING, logger="papita.redis.cache"):
            assert cache.get_or_set("tenant-a", "widgets", "k", loader) == loader.value
        assert loader.calls == 2
        assert "decode" in caplog.text

    def test_unserialisable_value_is_returned_but_not_cached(self, cache: VersionedCache) -> None:
        value = {"when": object()}
        calls: list[int] = []

        def loader() -> dict[str, object]:
            calls.append(1)
            return value

        assert cache.get_or_set("tenant-a", "widgets", "k", loader) is value
        assert cache.get_or_set("tenant-a", "widgets", "k", loader) is value
        assert len(calls) == 2

    def test_redis_errors_degrade_to_loader_without_logging_values(
        self, failing: Any, keys: KeyBuilder, caplog: pytest.LogCaptureFixture
    ) -> None:
        cache = VersionedCache(failing, keys, ttl=60)
        loader = Loader({"secret-ish": "value-123"})
        with caplog.at_level(logging.WARNING, logger="papita.redis.cache"):
            assert cache.get_or_set("tenant-a", "widgets", "k", loader) == loader.value
            assert cache.get_or_set("tenant-a", "widgets", "k", loader) == loader.value
            assert cache.invalidate("tenant-a", "widgets") is False
            assert cache.current_version("tenant-a", "widgets") is None
        assert loader.calls == 2
        assert "value-123" not in caplog.text
        assert "tenant-a" not in caplog.text
        assert all(r.error_type == "ConnectionError" for r in caplog.records)  # type: ignore[attr-defined]

    def test_write_error_still_returns_value(self, client: fakeredis.FakeRedis, keys: KeyBuilder) -> None:
        class ReadOnly:
            def __init__(self) -> None:
                self.get = client.get
                self.eval = client.eval
                self.evalsha = client.evalsha

            def set(self, *args: Any, **kwargs: Any) -> Any:
                from redis.exceptions import ReadOnlyError

                raise ReadOnlyError("replica")

        cache = VersionedCache(ReadOnly(), keys, ttl=60)
        assert cache.get_or_set("tenant-a", "widgets", "k", Loader([1])) == [1]

    def test_decode_responses_client(self, text_client: fakeredis.FakeRedis, keys: KeyBuilder) -> None:
        cache = VersionedCache(text_client, keys, ttl=60)
        loader = Loader()
        cache.get_or_set("tenant-a", "widgets", "k", loader)
        assert cache.get_or_set("tenant-a", "widgets", "k", loader) == loader.value
        assert isinstance(cache.current_version("tenant-a", "widgets"), int)
        assert loader.calls == 1

    def test_validation_errors_are_not_swallowed(self, cache: VersionedCache) -> None:
        with pytest.raises(ValueError, match="namespace"):
            cache.get_or_set("tenant-a", "bad namespace", "k", Loader())
        with pytest.raises(ValueError, match="tenant_id"):
            cache.invalidate("tenant a", "widgets")

    def test_rejects_bad_config(self, client: fakeredis.FakeRedis, keys: KeyBuilder) -> None:
        with pytest.raises(ValueError, match="ttl"):
            VersionedCache(client, keys, ttl=0)
        with pytest.raises(ValueError, match="version_ttl"):
            VersionedCache(client, keys, ttl=120, version_ttl=60)
