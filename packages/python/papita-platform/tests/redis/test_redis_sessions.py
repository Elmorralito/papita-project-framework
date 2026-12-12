from __future__ import annotations

import base64
import logging
import threading
from datetime import timedelta
from typing import Any

import fakeredis
import pytest

from papita.core.errors import ServiceUnavailableError
from papita.redis import KeyBuilder, RedisSessionStore, SessionRecord, digest_segment

IDLE = 60
ABSOLUTE = 150


def make(client: Any, keys: KeyBuilder, clock: Any, **kwargs: Any) -> RedisSessionStore:
    kwargs.setdefault("idle_timeout", IDLE)
    kwargs.setdefault("absolute_timeout", ABSOLUTE)
    return RedisSessionStore(client, keys, clock=clock, **kwargs)


def session_keys(client: fakeredis.FakeRedis) -> list[bytes]:
    found: list[bytes] = client.keys("*:session:s:*")  # type: ignore[assignment]
    return sorted(found)


def index_key(client: fakeredis.FakeRedis) -> bytes:
    found: list[bytes] = client.keys("*:session:p:*")  # type: ignore[assignment]
    (key,) = found
    return key


@pytest.fixture
def store(client: fakeredis.FakeRedis, keys: KeyBuilder, clock: Any) -> RedisSessionStore:
    return make(client, keys, clock)


class TestCreateAndTouch:
    def test_ids_are_random_256_bit_tokens(self, store: RedisSessionStore) -> None:
        ids = {store.create("user-1", "tenant-a") for _ in range(50)}
        assert len(ids) == 50
        for sid in ids:
            assert len(base64.urlsafe_b64decode(sid + "=")) == 32

    def test_round_trip(self, store: RedisSessionStore, clock: Any) -> None:
        sid = store.create("user-1", "tenant-a", {"ua": "test-agent", "mfa": True})
        record = store.touch(sid)
        assert isinstance(record, SessionRecord)
        assert record.session_id == sid
        assert record.principal_id == "user-1"
        assert record.tenant_id == "tenant-a"
        assert record.metadata == {"ua": "test-agent", "mfa": True}
        assert record.created_at.timestamp() == pytest.approx(clock.now)
        assert record.expires_at.timestamp() == pytest.approx(clock.now + IDLE)
        assert record.absolute_expires_at.timestamp() == pytest.approx(clock.now + ABSOLUTE)

    def test_repr_hides_session_id(self, store: RedisSessionStore) -> None:
        sid = store.create("user-1", "tenant-a")
        record = store.touch(sid)
        assert record is not None
        assert sid not in repr(record)

    def test_raw_ids_never_reach_redis(self, store: RedisSessionStore, client: fakeredis.FakeRedis) -> None:
        sid = store.create("user@example.com", "tenant-a")
        names = [*session_keys(client), index_key(client)]
        stored = [*client.hvals(session_keys(client)[0]), *client.zrange(index_key(client), 0, -1)]
        assert all(sid.encode() not in blob for blob in names + stored)
        assert all(b"user@example.com" not in name for name in names)

    def test_decode_responses_client(
        self, text_client: fakeredis.FakeRedis, keys: KeyBuilder, clock: Any
    ) -> None:
        store = make(text_client, keys, clock)
        sid = store.create("user-1", "tenant-a", {"k": "v"})
        record = store.touch(sid)
        assert record is not None
        assert record.metadata == {"k": "v"}

    def test_timedelta_config(self, client: fakeredis.FakeRedis, keys: KeyBuilder, clock: Any) -> None:
        store = make(
            client, keys, clock, idle_timeout=timedelta(minutes=1), absolute_timeout=timedelta(hours=1)
        )
        record = store.touch(store.create("user-1", "tenant-a"))
        assert record is not None
        assert record.expires_at.timestamp() == pytest.approx(clock.now + 60)


class TestExpiry:
    def test_idle_timeout_slides(self, store: RedisSessionStore, clock: Any) -> None:
        sid = store.create("user-1", "tenant-a")
        for _ in range(2):
            clock.advance(IDLE - 1)
            record = store.touch(sid)
            assert record is not None
            assert record.expires_at.timestamp() == pytest.approx(clock.now + IDLE)

    def test_idle_timeout_expires(
        self, store: RedisSessionStore, client: fakeredis.FakeRedis, clock: Any
    ) -> None:
        sid = store.create("user-1", "tenant-a")
        clock.advance(IDLE)
        assert store.touch(sid) is None
        assert session_keys(client) == []
        assert client.keys("*:session:p:*") == []

    def test_absolute_cap_is_never_exceeded(
        self, store: RedisSessionStore, client: fakeredis.FakeRedis, clock: Any
    ) -> None:
        sid = store.create("user-1", "tenant-a")
        absolute_at = clock.now + ABSOLUTE
        clock.advance(50)
        assert store.touch(sid) is not None
        clock.advance(50)
        record = store.touch(sid)
        assert record is not None
        assert record.expires_at.timestamp() == pytest.approx(absolute_at)
        (key,) = session_keys(client)
        assert 0 < client.pttl(key) <= 50_000
        clock.advance(49)
        assert store.touch(sid) is not None
        clock.advance(1)
        assert store.touch(sid) is None
        assert session_keys(client) == []

    def test_redis_ttl_tracks_idle_timeout(
        self, store: RedisSessionStore, client: fakeredis.FakeRedis
    ) -> None:
        store.create("user-1", "tenant-a")
        (key,) = session_keys(client)
        assert 0 < client.pttl(key) <= IDLE * 1000
        assert client.pttl(index_key(client)) >= (ABSOLUTE - 1) * 1000

    def test_lost_ttl_still_expires(
        self, store: RedisSessionStore, client: fakeredis.FakeRedis, clock: Any
    ) -> None:
        sid = store.create("user-1", "tenant-a")
        (key,) = session_keys(client)
        client.persist(key)
        clock.advance(IDLE + 1)
        assert store.touch(sid) is None

    def test_clock_skew_never_moves_last_seen_back(self, store: RedisSessionStore, clock: Any) -> None:
        sid = store.create("user-1", "tenant-a")
        clock.advance(40)
        assert store.touch(sid) is not None
        clock.advance(-30)
        assert store.touch(sid) is not None
        clock.advance(30 + IDLE)
        assert store.touch(sid) is None


class TestRevocation:
    def test_revoke(self, store: RedisSessionStore, client: fakeredis.FakeRedis) -> None:
        sid = store.create("user-1", "tenant-a")
        other = store.create("user-1", "tenant-a")
        assert store.revoke(sid) is True
        assert store.revoke(sid) is False
        assert store.touch(sid) is None
        assert store.touch(other) is not None
        assert client.zcard(index_key(client)) == 1

    def test_revoke_all(self, store: RedisSessionStore) -> None:
        mine = [store.create("user-1", "tenant-a") for _ in range(3)]
        theirs = store.create("user-2", "tenant-a")
        store.revoke(mine[0])
        assert store.revoke_all("user-1") == 2
        assert all(store.touch(sid) is None for sid in mine)
        assert store.touch(theirs) is not None
        assert store.revoke_all("user-1") == 0

    @pytest.mark.parametrize("bad", ["", "short", "has space in it 0123456789", "x" * 257, None, 42])
    def test_malformed_ids_short_circuit(self, failing: Any, keys: KeyBuilder, clock: Any, bad: Any) -> None:
        store = make(failing, keys, clock)
        assert store.touch(bad) is None
        assert store.revoke(bad) is False
        assert failing.calls == 0

    def test_unknown_id(self, store: RedisSessionStore) -> None:
        unknown = base64.urlsafe_b64encode(bytes(32)).decode().rstrip("=")
        assert store.touch(unknown) is None
        assert store.revoke(unknown) is False


class TestConcurrencyCap:
    def test_evicts_oldest(
        self,
        client: fakeredis.FakeRedis,
        keys: KeyBuilder,
        clock: Any,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        store = make(client, keys, clock, max_sessions_per_principal=2)
        first = store.create("user-1", "tenant-a")
        second = store.create("user-1", "tenant-a")
        with caplog.at_level(logging.INFO, logger="papita.redis.sessions"):
            third = store.create("user-1", "tenant-a")
        assert "evicted oldest" in caplog.text
        assert first not in caplog.text
        assert store.touch(first) is None
        assert store.touch(second) is not None
        assert store.touch(third) is not None
        assert client.zcard(index_key(client)) == 2
        assert store.touch(store.create("user-2", "tenant-a")) is not None

    def test_stale_entries_do_not_count(
        self, client: fakeredis.FakeRedis, keys: KeyBuilder, clock: Any
    ) -> None:
        store = make(client, keys, clock, max_sessions_per_principal=2)
        expired = store.create("user-1", "tenant-a")
        keep = store.create("user-1", "tenant-a")
        client.delete(keys.build("session", "s", digest_segment(expired)))
        store.create("user-1", "tenant-a")
        assert store.touch(keep) is not None
        assert client.zcard(index_key(client)) == 2

    def test_cap_holds_under_concurrency(
        self, client: fakeredis.FakeRedis, keys: KeyBuilder, clock: Any
    ) -> None:
        store = make(client, keys, clock, max_sessions_per_principal=3)
        created: list[str] = []
        lock = threading.Lock()

        def login() -> None:
            sid = store.create("user-1", "tenant-a")
            with lock:
                created.append(sid)

        threads = [threading.Thread(target=login) for _ in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert len(created) == 20
        assert sum(store.touch(sid) is not None for sid in created) == 3
        assert len(session_keys(client)) == 3


class TestValidation:
    def test_metadata_limits(self, store: RedisSessionStore) -> None:
        with pytest.raises(ValueError, match="metadata exceeds"):
            store.create("user-1", "tenant-a", {"blob": "x" * 5000})
        with pytest.raises(TypeError):
            store.create("user-1", "tenant-a", {"obj": object()})

    @pytest.mark.parametrize(
        ("principal", "tenant", "match"),
        [
            ("", "tenant-a", "principal_id"),
            ("p" * 257, "tenant-a", "principal_id"),
            ("user-1", "a:b", "tenant_id"),
        ],
    )
    def test_rejects_bad_identity(
        self, store: RedisSessionStore, principal: str, tenant: str, match: str
    ) -> None:
        with pytest.raises(ValueError, match=match):
            store.create(principal, tenant)

    def test_revoke_all_rejects_bad_principal(self, store: RedisSessionStore) -> None:
        with pytest.raises(ValueError, match="principal_id"):
            store.revoke_all("")

    @pytest.mark.parametrize(
        ("kwargs", "match"),
        [
            ({"idle_timeout": 0}, "idle_timeout"),
            ({"absolute_timeout": -1}, "absolute_timeout"),
            ({"idle_timeout": 120, "absolute_timeout": 60}, "absolute_timeout must be"),
            ({"max_sessions_per_principal": 0}, "max_sessions_per_principal"),
        ],
    )
    def test_rejects_bad_config(
        self, client: fakeredis.FakeRedis, keys: KeyBuilder, clock: Any, kwargs: dict[str, Any], match: str
    ) -> None:
        with pytest.raises(ValueError, match=match):
            make(client, keys, clock, **kwargs)


class TestUnreadableRecords:
    @pytest.mark.parametrize(
        ("field", "value"),
        [("metadata", "not-json"), ("metadata", "[1]"), ("principal", ""), ("created", "")],
    )
    def test_treated_as_absent(
        self, store: RedisSessionStore, client: fakeredis.FakeRedis, field: str, value: str
    ) -> None:
        sid = store.create("user-1", "tenant-a")
        (key,) = session_keys(client)
        client.hset(key, field, value)
        assert store.touch(sid) is None

    @pytest.mark.parametrize("field", ["seen", "absolute", "idle"])
    def test_missing_timestamps_invalidate(
        self, store: RedisSessionStore, client: fakeredis.FakeRedis, field: str
    ) -> None:
        sid = store.create("user-1", "tenant-a")
        (key,) = session_keys(client)
        client.hdel(key, field)
        assert store.touch(sid) is None
        assert session_keys(client) == []

    def test_wrong_type_fails_closed(self, store: RedisSessionStore, client: fakeredis.FakeRedis) -> None:
        sid = store.create("user-1", "tenant-a")
        (key,) = session_keys(client)
        client.delete(key)
        client.set(key, "not-a-hash")
        with pytest.raises(ServiceUnavailableError):
            store.touch(sid)


class TestFailsClosed:
    def test_every_operation_raises_when_redis_is_down(
        self, failing: Any, keys: KeyBuilder, clock: Any
    ) -> None:
        store = make(failing, keys, clock, max_sessions_per_principal=2)
        sid = base64.urlsafe_b64encode(bytes(32)).decode().rstrip("=")
        with pytest.raises(ServiceUnavailableError):
            store.create("user-1", "tenant-a")
        with pytest.raises(ServiceUnavailableError):
            store.touch(sid)
        with pytest.raises(ServiceUnavailableError):
            store.revoke(sid)
        with pytest.raises(ServiceUnavailableError):
            store.revoke_all("user-1")
        assert failing.calls == 4

    def test_outage_never_validates_a_live_session(
        self, flaky: Any, keys: KeyBuilder, clock: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        store = make(flaky, keys, clock)
        sid = store.create("user-1", "tenant-a")
        assert store.touch(sid) is not None
        flaky.down = True
        with pytest.raises(ServiceUnavailableError) as excinfo:
            store.touch(sid)
        assert excinfo.value.http_status == 503
        assert "failing closed" in caplog.text
        assert sid not in caplog.text
        flaky.down = False
        assert store.touch(sid) is not None

    def test_failed_revocation_is_reported(self, flaky: Any, keys: KeyBuilder, clock: Any) -> None:
        store = make(flaky, keys, clock)
        sid = store.create("user-1", "tenant-a")
        flaky.down = True
        with pytest.raises(ServiceUnavailableError):
            store.revoke(sid)
        with pytest.raises(ServiceUnavailableError):
            store.revoke_all("user-1")
        flaky.down = False
        assert store.revoke_all("user-1") == 1
