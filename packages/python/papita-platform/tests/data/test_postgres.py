"""Integration tests against a real PostgreSQL (testcontainers or PAPITA_TEST_DATABASE_URL)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import timedelta

import pytest
from sqlalchemy import Engine, MetaData, String, select, text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from papita.core import context
from papita.core.idempotency import (
    IdempotencyInProgressError,
    IdempotencyKeyReusedError,
    IdempotencyScope,
    StoredResponse,
)
from papita.data import Base, TenancyConfig, TenancyMode, TenantOwnedMixin, TenantSessionFactory, build_engine
from papita.data.idempotency import PostgresIdempotencyStore, idempotency_table, purge_expired
from papita.data.migrations import (
    append_only_sql,
    create_app_role_sql,
    enable_tenant_rls_sql,
    grant_sql,
)
from papita.data.outbox import DEAD, SENT, OutboxEvent, OutboxRelay, OutboxWriter, outbox_table
from papita.testing.rls import assert_rls_coverage

pytestmark = pytest.mark.postgres

TENANT_A = uuid.UUID("11111111-1111-1111-1111-111111111111")
TENANT_B = uuid.UUID("22222222-2222-2222-2222-222222222222")


class Item(TenantOwnedMixin, Base):
    __tablename__ = "items"
    name: Mapped[str] = mapped_column(String(64))


class Unprotected(TenantOwnedMixin, Base):
    __tablename__ = "unprotected"


infra = MetaData()
IDEMPOTENCY = idempotency_table(infra)
OUTBOX = outbox_table(infra)


@pytest.fixture(scope="module")
def engine(postgres_url: str) -> Iterator[Engine]:
    eng = build_engine(postgres_url, application_name="papita-tests")
    Base.metadata.drop_all(eng)
    infra.drop_all(eng)
    with eng.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS ledger"))
        Base.metadata.create_all(conn)
        infra.create_all(conn)
        conn.execute(text("CREATE TABLE ledger (id serial PRIMARY KEY, amount int NOT NULL)"))
        conn.execute(text(create_app_role_sql("papita_app")))
        conn.execute(text(create_app_role_sql("papita_app")))  # re-runnable
        for table in ("items", "unprotected", "ledger"):
            conn.execute(text(grant_sql(table, "papita_app", ["SELECT", "INSERT", "UPDATE", "DELETE"])))
        conn.execute(text("GRANT USAGE ON SEQUENCE ledger_id_seq TO papita_app"))
        for statement in enable_tenant_rls_sql("items") + enable_tenant_rls_sql("items"):
            conn.execute(text(statement))
        for statement in append_only_sql("ledger"):
            conn.execute(text(statement))
    yield eng
    eng.dispose()


@pytest.fixture
def factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
def tenants(factory: sessionmaker[Session]) -> TenantSessionFactory:
    return TenantSessionFactory(factory)


def test_rls_isolates_tenants(tenants: TenantSessionFactory) -> None:
    with tenants.tenant_session(TENANT_A) as s, s.begin():
        s.add(Item(tenant_id=TENANT_A, name="a-item"))
    with tenants.tenant_session(TENANT_B) as s, s.begin():
        assert s.scalars(select(Item.name)).all() == []
    with tenants.tenant_session(TENANT_A) as s, s.begin():
        assert "a-item" in s.scalars(select(Item.name)).all()


def test_rls_with_check_blocks_cross_tenant_insert(tenants: TenantSessionFactory) -> None:
    with tenants.tenant_session(TENANT_B) as s, pytest.raises(ProgrammingError), s.begin():
        s.add(Item(tenant_id=TENANT_A, name="smuggled"))


def test_role_and_setting_do_not_leak_to_pool(tenants: TenantSessionFactory, engine: Engine) -> None:
    with tenants.tenant_session(TENANT_A) as s, s.begin():
        s.execute(select(Item.id)).all()
    with engine.connect() as conn:
        assert conn.execute(text("SELECT current_setting('app.tenant_id', true)")).scalar() in (None, "")
        assert conn.execute(text("SELECT current_user")).scalar() != "papita_app"


def test_unbound_app_role_sees_nothing(engine: Engine, tenants: TenantSessionFactory) -> None:
    with tenants.tenant_session(TENANT_A) as s, s.begin():
        s.add(Item(tenant_id=TENANT_A, name="hidden"))
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL ROLE papita_app"))
        assert conn.execute(text("SELECT count(*) FROM items")).scalar() == 0


def test_tenant_from_context_and_single_owner(factory: sessionmaker[Session]) -> None:
    multi = TenantSessionFactory(factory)
    with pytest.raises(PermissionError), multi.tenant_session():
        pass
    with context.bind(tenant_id=str(TENANT_B)), multi.tenant_session() as s, s.begin():
        s.add(Item(tenant_id=TENANT_B, name="from-context"))
    single = TenantSessionFactory(factory, TenancyConfig(mode=TenancyMode.SINGLE_OWNER))
    with single.tenant_session(TENANT_A) as s, s.begin():
        owner = single.config.single_owner_tenant
        s.add(Item(tenant_id=owner, name="owner-item"))
        assert s.scalars(select(Item.tenant_id).distinct()).all() == [owner]


def test_append_only(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL ROLE papita_app"))
        conn.execute(text("INSERT INTO ledger (amount) VALUES (10)"))
    for statement in ("UPDATE ledger SET amount = 0", "DELETE FROM ledger", "TRUNCATE ledger"):
        with pytest.raises(DBAPIError), engine.begin() as conn:
            conn.execute(text(statement))
        with engine.connect() as conn, conn.begin():
            conn.execute(text("SET LOCAL ROLE papita_app"))
            with pytest.raises(DBAPIError):
                conn.execute(text(statement))


def test_rls_coverage_assertion(engine: Engine) -> None:
    with engine.connect() as conn:
        with pytest.raises(AssertionError, match="unprotected: missing ENABLE, FORCE, policy"):
            assert_rls_coverage(conn, exempt=["idempotency_keys", "outbox_events"])
        assert_rls_coverage(conn, exempt=["unprotected", "idempotency_keys", "outbox_events"])


def test_rls_coverage_requires_tenant_policy_for_app_role(engine: Engine) -> None:
    with engine.connect() as conn:
        tx = conn.begin()
        try:
            conn.execute(text("CREATE SCHEMA rls_probe"))
            with pytest.raises(AssertionError, match="no tables"):
                assert_rls_coverage(conn, schema="rls_probe")
            conn.execute(text("CREATE TABLE rls_probe.docs (tenant_id uuid NOT NULL, body text)"))
            conn.execute(text("ALTER TABLE rls_probe.docs ENABLE ROW LEVEL SECURITY"))
            conn.execute(text("ALTER TABLE rls_probe.docs FORCE ROW LEVEL SECURITY"))
            conn.execute(text("CREATE POLICY open_all ON rls_probe.docs TO papita_app USING (true)"))
            with pytest.raises(AssertionError, match="docs: missing policy"):
                assert_rls_coverage(conn, schema="rls_probe")
            for statement in enable_tenant_rls_sql("rls_probe.docs"):
                conn.execute(text(statement))
            with pytest.raises(AssertionError, match="docs: permissive policy open_all does not filter"):
                assert_rls_coverage(conn, schema="rls_probe")
            conn.execute(text("DROP POLICY open_all ON rls_probe.docs"))
            assert_rls_coverage(conn, schema="rls_probe")
            conn.execute(
                text(
                    "CREATE POLICY open_insert ON rls_probe.docs FOR INSERT TO PUBLIC "
                    "WITH CHECK (body IS NOT NULL)"
                )
            )
            with pytest.raises(AssertionError, match="docs: permissive policy open_insert does not filter"):
                assert_rls_coverage(conn, schema="rls_probe")
            conn.execute(text("DROP POLICY open_insert ON rls_probe.docs"))
            conn.execute(
                text(
                    "CREATE POLICY ops_only ON rls_probe.docs AS RESTRICTIVE TO papita_app "
                    "USING (body IS NOT NULL)"
                )
            )
            assert_rls_coverage(conn, schema="rls_probe")
            with pytest.raises(AssertionError, match="docs: missing policy"):
                assert_rls_coverage(conn, schema="rls_probe", app_role="papita_other")
        finally:
            tx.rollback()


def test_rls_coverage_sees_inherited_roles_and_subquery_bypasses(engine: Engine) -> None:
    with engine.connect() as conn:
        tx = conn.begin()
        try:
            conn.execute(text("CREATE SCHEMA rls_probe"))
            conn.execute(text("CREATE TABLE rls_probe.admins (tenant_id uuid, name text)"))
            conn.execute(text("CREATE TABLE rls_probe.docs (tenant_id uuid NOT NULL, body text)"))
            for statement in enable_tenant_rls_sql("rls_probe.docs"):
                conn.execute(text(statement))
            assert_rls_coverage(conn, schema="rls_probe", exempt=["admins"])

            conn.execute(text("CREATE ROLE papita_readers NOLOGIN"))
            conn.execute(text("GRANT papita_readers TO papita_app"))
            conn.execute(text("CREATE POLICY readers_all ON rls_probe.docs TO papita_readers USING (true)"))
            with pytest.raises(AssertionError, match="docs: permissive policy readers_all does not filter"):
                assert_rls_coverage(conn, schema="rls_probe", exempt=["admins"])
            conn.execute(text("DROP POLICY readers_all ON rls_probe.docs"))

            conn.execute(
                text(
                    "CREATE POLICY admin_bypass ON rls_probe.docs TO papita_app USING (EXISTS ("
                    "SELECT 1 FROM rls_probe.admins a WHERE a.tenant_id IS NOT NULL AND a.name = current_user))"
                )
            )
            with pytest.raises(AssertionError, match="docs: permissive policy admin_bypass does not filter"):
                assert_rls_coverage(conn, schema="rls_probe", exempt=["admins"])
            conn.execute(text("DROP POLICY admin_bypass ON rls_probe.docs"))

            conn.execute(
                text(
                    "CREATE POLICY member ON rls_probe.docs TO papita_readers USING (EXISTS ("
                    "SELECT 1 FROM rls_probe.admins a WHERE a.tenant_id = docs.tenant_id))"
                )
            )
            assert_rls_coverage(conn, schema="rls_probe", exempt=["admins"])
        finally:
            tx.rollback()


def test_rls_shared_null_select_and_partitioned_tables(engine: Engine) -> None:
    with engine.connect() as conn:
        tx = conn.begin()
        try:
            conn.execute(text("CREATE SCHEMA rls_probe"))
            conn.execute(
                text("CREATE TABLE rls_probe.categories (id serial PRIMARY KEY, owner_id uuid, name text)")
            )
            conn.execute(
                text(
                    "CREATE TABLE rls_probe.txns (id int NOT NULL, owner_id uuid, occurred_at date NOT NULL) "
                    "PARTITION BY RANGE (occurred_at)"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE rls_probe.txns_2025 PARTITION OF rls_probe.txns "
                    "FOR VALUES FROM ('2025-01-01') TO ('2026-01-01')"
                )
            )
            conn.execute(text("GRANT USAGE ON SCHEMA rls_probe TO papita_app"))
            for table in ("rls_probe.categories", "rls_probe.txns", "rls_probe.txns_2025"):
                conn.execute(text(grant_sql(table, "papita_app", ["SELECT", "INSERT", "UPDATE", "DELETE"])))
            conn.execute(text("GRANT USAGE ON SEQUENCE rls_probe.categories_id_seq TO papita_app"))
            for statement in enable_tenant_rls_sql(
                "rls_probe.categories", column="owner_id", allow_shared_null_select=True
            ):
                conn.execute(text(statement))
            for statement in enable_tenant_rls_sql(
                "rls_probe.txns", column="owner_id", allow_shared_null_select=True, include_partitions=True
            ):
                conn.execute(text(statement))

            conn.execute(text("INSERT INTO rls_probe.categories (owner_id, name) VALUES (NULL, 'Global')"))
            conn.execute(
                text("INSERT INTO rls_probe.categories (owner_id, name) VALUES (:t, 'TenantA')"),
                {"t": str(TENANT_A)},
            )
            conn.execute(
                text(
                    "INSERT INTO rls_probe.txns (id, owner_id, occurred_at) "
                    "VALUES (1, :ta, '2025-06-01'), (2, :tb, '2025-07-01'), (3, NULL, '2025-08-01')"
                ),
                {"ta": str(TENANT_A), "tb": str(TENANT_B)},
            )
            assert_rls_coverage(conn, schema="rls_probe", tenant_column="owner_id")

            conn.execute(text("SET LOCAL ROLE papita_app"))
            conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(TENANT_B)})
            visible = (
                conn.execute(text("SELECT name FROM rls_probe.categories ORDER BY name")).scalars().all()
            )
            assert visible == ["Global"]
            part_rows = conn.execute(text("SELECT id FROM rls_probe.txns_2025 ORDER BY id")).scalars().all()
            assert part_rows == [2, 3]
            conn.execute(text("SAVEPOINT sp_write"))
            with pytest.raises(ProgrammingError):
                conn.execute(
                    text("INSERT INTO rls_probe.categories (owner_id, name) VALUES (NULL, 'Smuggled')")
                )
            conn.execute(text("ROLLBACK TO SAVEPOINT sp_write"))
            assert (
                conn.execute(
                    text("UPDATE rls_probe.categories SET name = 'X' WHERE owner_id IS NULL")
                ).rowcount
                == 0
            )
            assert conn.execute(text("DELETE FROM rls_probe.categories WHERE owner_id IS NULL")).rowcount == 0
        finally:
            tx.rollback()


def test_app_role_refuses_existing_bypassrls_role(engine: Engine) -> None:
    with engine.connect() as conn:
        tx = conn.begin()
        try:
            conn.execute(text("CREATE ROLE papita_bypass NOLOGIN BYPASSRLS"))
            with pytest.raises(DBAPIError, match="bypasses row-level security"):
                conn.execute(text(create_app_role_sql("papita_bypass")))
        finally:
            tx.rollback()


def test_idempotency_concurrent_duplicate_is_in_progress(factory: sessionmaker[Session]) -> None:
    scope = IdempotencyScope(str(TENANT_A), "user-3", "POST", "/v1/items", f"key-{uuid.uuid4().hex}")
    with factory() as first, first.begin():
        assert PostgresIdempotencyStore(first, IDEMPOTENCY).begin(scope, "h") is None
        with factory() as second, second.begin(), pytest.raises(IdempotencyInProgressError):
            PostgresIdempotencyStore(second, IDEMPOTENCY).begin(scope, "h")


def test_idempotency_store(factory: sessionmaker[Session]) -> None:
    scope = IdempotencyScope(str(TENANT_A), "user-1", "POST", "/v1/items", f"key-{uuid.uuid4().hex}")
    with factory() as s, s.begin():
        store = PostgresIdempotencyStore(s, IDEMPOTENCY)
        assert store.begin(scope, "h1") is None
        store.complete(scope, "h1", StoredResponse(201, {"id": "x"}, {"location": "/v1/items/x"}))
    with factory() as s, s.begin():
        store = PostgresIdempotencyStore(s, IDEMPOTENCY)
        replay = store.begin(scope, "h1")
        assert replay == StoredResponse(201, {"id": "x"}, {"location": "/v1/items/x"})
        with pytest.raises(IdempotencyKeyReusedError):
            store.begin(scope, "h2")
    other = IdempotencyScope(str(TENANT_B), "user-1", "POST", "/v1/items", scope.key)
    with factory() as s, s.begin():
        assert PostgresIdempotencyStore(s, IDEMPOTENCY).begin(other, "h2") is None


def test_idempotency_expiry_and_purge(factory: sessionmaker[Session]) -> None:
    scope = IdempotencyScope(str(TENANT_A), "user-2", "POST", "/v1/x", f"key-{uuid.uuid4().hex}")
    live = IdempotencyScope(str(TENANT_B), "user-2", "POST", "/v1/x", scope.key)
    with factory() as s, s.begin():
        PostgresIdempotencyStore(s, IDEMPOTENCY, ttl=timedelta(seconds=-1)).complete(
            scope, "h", StoredResponse(200, None)
        )
        PostgresIdempotencyStore(s, IDEMPOTENCY).complete(live, "h", StoredResponse(200, None))
    with factory() as s, s.begin():
        assert purge_expired(s, IDEMPOTENCY) >= 1
    with factory() as s, s.begin():
        assert PostgresIdempotencyStore(s, IDEMPOTENCY).begin(live, "h") is not None


def test_outbox_relay(factory: sessionmaker[Session], engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(OUTBOX.delete())
    with context.bind(correlation_id="corr-outbox-1"), factory() as s, s.begin():
        writer = OutboxWriter(s, OUTBOX)
        good = writer.add("item.created", {"id": "1"})
        bad = writer.add("item.broken", {"id": "2"})

    published: list[OutboxEvent] = []

    def publisher(event: OutboxEvent) -> None:
        if event.topic == "item.broken":
            raise RuntimeError("broker password=hunter2 refused")
        published.append(event)

    relay = OutboxRelay(factory, OUTBOX, publisher, max_attempts=1)
    assert relay.relay_once() == 2
    assert [e.id for e in published] == [good]
    assert published[0].correlation_id == "corr-outbox-1"
    with engine.connect() as conn:
        rows = dict(conn.execute(select(OUTBOX.c.id, OUTBOX.c.status)).all())
        err = conn.execute(select(OUTBOX.c.last_error).where(OUTBOX.c.id == bad)).scalar_one()
    assert rows == {good: SENT, bad: DEAD}
    assert "hunter2" not in err
    assert relay.relay_once() == 0
