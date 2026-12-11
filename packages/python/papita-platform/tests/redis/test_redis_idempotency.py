from __future__ import annotations

import secrets
from typing import Any

import fakeredis
import pytest

from papita.core.errors import ServiceUnavailableError
from papita.core.idempotency import (
    NO_TENANT,
    IdempotencyInProgressError,
    IdempotencyKeyReusedError,
    IdempotencyScope,
    IdempotencyStore,
    StoredResponse,
    request_hash,
    run_idempotent,
)
from papita.redis import KeyBuilder, RedisIdempotencyStore, run_idempotent_releasing


def scope(tenant: str = "tenant-a", key: str | None = None) -> IdempotencyScope:
    return IdempotencyScope(
        tenant_id=tenant,
        principal_id="user-1",
        method="post",
        route="/widgets",
        key=key or f"idem-{secrets.token_hex(8)}",
    )


RESPONSE = StoredResponse(
    status_code=201, body={"id": 7, "name": "caf\u00e9"}, headers={"Location": "/widgets/7"}
)


@pytest.fixture
def store(client: fakeredis.FakeRedis, keys: KeyBuilder) -> RedisIdempotencyStore:
    return RedisIdempotencyStore(client, keys, ttl_seconds=3600, pending_ttl_seconds=30)


class TestRedisIdempotencyStore:
    def test_satisfies_core_protocol(self, store: RedisIdempotencyStore) -> None:
        port: IdempotencyStore = store
        sc, h = scope(), request_hash({"name": "x"})
        calls: list[int] = []

        def execute() -> StoredResponse:
            calls.append(1)
            return RESPONSE

        assert run_idempotent(port, sc, h, execute) == (RESPONSE, False)
        assert run_idempotent(port, sc, h, execute) == (RESPONSE, True)
        assert len(calls) == 1

    def test_claim_conflict_and_replay(self, store: RedisIdempotencyStore) -> None:
        sc, h = scope(), request_hash({"a": 1})
        assert store.begin(sc, h) is None
        with pytest.raises(IdempotencyInProgressError):
            store.begin(sc, h)
        with pytest.raises(IdempotencyKeyReusedError):
            store.begin(sc, request_hash({"a": 2}))
        store.complete(sc, h, RESPONSE)
        assert store.begin(sc, h) == RESPONSE
        with pytest.raises(IdempotencyKeyReusedError):
            store.begin(sc, request_hash({"a": 2}))

    def test_ttls(self, store: RedisIdempotencyStore, client: fakeredis.FakeRedis) -> None:
        sc, h = scope(), request_hash({})
        store.begin(sc, h)
        (key,) = client.keys("*idempotency*")
        assert 0 < client.pttl(key) <= 30_000
        store.complete(sc, h, RESPONSE)
        assert 30_000 < client.pttl(key) <= 3_600_000

    def test_scopes_are_isolated(self, store: RedisIdempotencyStore) -> None:
        h = request_hash({})
        key = "shared-key-0001"
        assert store.begin(scope("tenant-a", key), h) is None
        assert store.begin(scope("tenant-b", key), h) is None
        assert store.begin(scope(NO_TENANT, key), h) is None

    def test_complete_never_overwrites(self, store: RedisIdempotencyStore) -> None:
        sc, h = scope(), request_hash({})
        store.begin(sc, h)
        store.complete(sc, h, RESPONSE)
        store.complete(sc, h, StoredResponse(status_code=500, body=None))
        assert store.begin(sc, h) == RESPONSE

    def test_complete_skips_claim_of_different_request(
        self, store: RedisIdempotencyStore, caplog: pytest.LogCaptureFixture
    ) -> None:
        sc = scope()
        store.begin(sc, request_hash({"a": 1}))
        store.complete(sc, request_hash({"a": 2}), RESPONSE)
        assert "different request" in caplog.text
        with pytest.raises(IdempotencyInProgressError):
            store.begin(sc, request_hash({"a": 1}))

    def test_complete_after_pending_expired_still_stores(
        self, store: RedisIdempotencyStore, client: fakeredis.FakeRedis
    ) -> None:
        sc, h = scope(), request_hash({})
        store.begin(sc, h)
        client.flushall()
        store.complete(sc, h, RESPONSE)
        assert store.begin(sc, h) == RESPONSE

    def test_abandon_semantics(self, store: RedisIdempotencyStore) -> None:
        sc, h = scope(), request_hash({})
        stored, claim_id = store.begin_claim(sc, h)
        assert stored is None and claim_id is not None
        assert store.abandon(sc, request_hash({"other": True}), claim_id) is False
        assert store.abandon(sc, h, secrets.token_urlsafe(16)) is False
        assert store.abandon(sc, h, claim_id) is True
        assert store.abandon(sc, h, claim_id) is False
        _, claim_id = store.begin_claim(sc, h)
        assert claim_id is not None
        store.complete(sc, h, RESPONSE, claim_id=claim_id)
        assert store.abandon(sc, h, claim_id) is False
        assert store.begin(sc, h) == RESPONSE
        assert store.begin_claim(sc, h) == (RESPONSE, None)

    def test_pending_marker_carries_random_claim_id(
        self, store: RedisIdempotencyStore, client: fakeredis.FakeRedis
    ) -> None:
        sc, h = scope(), request_hash({})
        _, claim_id = store.begin_claim(sc, h)
        (key,) = client.keys("*idempotency*")
        assert client.get(key) == f"P|{h}|{claim_id}".encode()
        client.delete(key)
        _, second = store.begin_claim(sc, h)
        assert second != claim_id

    def test_late_failure_does_not_release_newer_claim(
        self, store: RedisIdempotencyStore, client: fakeredis.FakeRedis
    ) -> None:
        sc, h = scope(), request_hash({})
        _, first = store.begin_claim(sc, h)
        (key,) = client.keys("*idempotency*")
        client.delete(key)  # the first claim's pending TTL elapsed
        _, second = store.begin_claim(sc, h)
        assert first is not None and second is not None
        assert store.abandon(sc, h, first) is False
        with pytest.raises(IdempotencyInProgressError):
            store.begin(sc, h)
        assert store.abandon(sc, h, second) is True

    def test_stale_claim_cannot_complete_newer_claim(
        self, store: RedisIdempotencyStore, client: fakeredis.FakeRedis, caplog: pytest.LogCaptureFixture
    ) -> None:
        sc, h = scope(), request_hash({})
        _, first = store.begin_claim(sc, h)
        (key,) = client.keys("*idempotency*")
        client.delete(key)
        _, second = store.begin_claim(sc, h)
        store.complete(sc, h, StoredResponse(status_code=500, body=None), claim_id=first)
        assert "different request" in caplog.text
        with pytest.raises(IdempotencyInProgressError):
            store.begin(sc, h)
        store.complete(sc, h, RESPONSE, claim_id=second)
        assert store.begin(sc, h) == RESPONSE

    @pytest.mark.parametrize("bad", ["", "short", "a" * 10 + "|" + "b" * 10, "x" * 65])
    def test_rejects_bad_claim_id(self, store: RedisIdempotencyStore, bad: str) -> None:
        sc, h = scope(), request_hash({})
        with pytest.raises(ValueError, match="claim_id"):
            store.abandon(sc, h, bad)
        with pytest.raises(ValueError, match="claim_id"):
            store.complete(sc, h, RESPONSE, claim_id=bad)

    def test_corrupt_record_fails_closed(
        self, store: RedisIdempotencyStore, client: fakeredis.FakeRedis
    ) -> None:
        sc, h = scope(), request_hash({})
        store.begin(sc, h)
        (key,) = client.keys("*idempotency*")
        client.set(key, f"D|{h}|not-json")
        with pytest.raises(IdempotencyInProgressError):
            store.begin(sc, h)

    def test_non_json_body_raises(self, store: RedisIdempotencyStore) -> None:
        sc, h = scope(), request_hash({})
        store.begin(sc, h)
        with pytest.raises(TypeError):
            store.complete(sc, h, StoredResponse(status_code=200, body=object()))

    @pytest.mark.parametrize("bad", ["", "has|pipe", "new\nline", "x" * 257])
    def test_rejects_bad_hash(self, store: RedisIdempotencyStore, bad: str) -> None:
        with pytest.raises(ValueError, match="req_hash"):
            store.begin(scope(), bad)

    def test_decode_responses_client(self, text_client: fakeredis.FakeRedis, keys: KeyBuilder) -> None:
        store = RedisIdempotencyStore(text_client, keys)
        sc, h = scope(), request_hash({})
        store.begin(sc, h)
        store.complete(sc, h, RESPONSE)
        assert store.begin(sc, h) == RESPONSE

    @pytest.mark.parametrize(("ttl", "pending"), [(10, 0), (10, 20)])
    def test_rejects_bad_config(
        self, client: fakeredis.FakeRedis, keys: KeyBuilder, ttl: int, pending: int
    ) -> None:
        with pytest.raises(ValueError, match="pending_ttl_seconds"):
            RedisIdempotencyStore(client, keys, ttl_seconds=ttl, pending_ttl_seconds=pending)


class TestRedisFailures:
    def test_begin_fails_closed(self, failing: Any, keys: KeyBuilder) -> None:
        store = RedisIdempotencyStore(failing, keys)
        with pytest.raises(ServiceUnavailableError):
            store.begin(scope(), request_hash({}))

    def test_complete_and_abandon_do_not_raise(self, failing: Any, keys: KeyBuilder) -> None:
        store = RedisIdempotencyStore(failing, keys)
        store.complete(scope(), request_hash({}), RESPONSE)
        assert store.abandon(scope(), request_hash({}), secrets.token_urlsafe(16)) is False
        assert failing.calls == 2


class TestRunIdempotentReleasing:
    def test_success_then_replay(self, store: RedisIdempotencyStore) -> None:
        sc, h = scope(), request_hash({})
        assert run_idempotent_releasing(store, sc, h, lambda: RESPONSE) == (RESPONSE, False)
        assert run_idempotent_releasing(store, sc, h, lambda: RESPONSE) == (RESPONSE, True)

    def test_failure_releases_claim(self, store: RedisIdempotencyStore) -> None:
        sc, h = scope(), request_hash({})

        def boom() -> StoredResponse:
            raise RuntimeError("downstream failed")

        with pytest.raises(RuntimeError, match="downstream"):
            run_idempotent_releasing(store, sc, h, boom)
        assert run_idempotent_releasing(store, sc, h, lambda: RESPONSE) == (RESPONSE, False)

    def test_three_overlapping_executions(
        self, store: RedisIdempotencyStore, client: fakeredis.FakeRedis
    ) -> None:
        sc, h = scope(), request_hash({})
        calls: list[str] = []
        second: dict[str, str | None] = {}

        def slow_then_fail() -> StoredResponse:
            calls.append("first")
            (key,) = client.keys("*idempotency*")
            client.delete(key)  # the first claim outlived pending_ttl_seconds
            second["claim"] = store.begin_claim(sc, h)[1]
            calls.append("second")
            raise RuntimeError("first execution failed late")

        with pytest.raises(RuntimeError, match="late"):
            run_idempotent_releasing(store, sc, h, slow_then_fail)
        with pytest.raises(IdempotencyInProgressError):
            run_idempotent_releasing(store, sc, h, lambda: RESPONSE)
        store.complete(sc, h, RESPONSE, claim_id=second["claim"])
        assert run_idempotent_releasing(store, sc, h, lambda: StoredResponse(status_code=500, body=None)) == (
            RESPONSE,
            True,
        )
        assert calls == ["first", "second"]
