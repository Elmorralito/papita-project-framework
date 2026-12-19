# `papita.data`

Extras: `papita-platform[sqlalchemy,postgres]`. SQLAlchemy 2.0 building blocks with Postgres
row-level security (RLS) for tenant isolation. PostgreSQL only: `build_engine` refuses SQLite
(it has no RLS) unless `allow_sqlite=True` is passed for throwaway local tooling.

## Use it for

- Declarative models with the naming convention, timestamps, audit columns, soft delete and
  composite `(tenant_id, id)` keys.
- Tenant-scoped sessions that switch to a `NOBYPASSRLS` role and set the tenant per
  transaction.
- Migrations that create the app role, grant privileges, enable RLS and make tables
  append-only.
- Exactly-once request handling (`PostgresIdempotencyStore`) and reliable side effects
  (`OutboxWriter` + `OutboxRelay`).

## Quick start

```python
from sqlalchemy.orm import Mapped, mapped_column, sessionmaker
from papita.data import (
    Base,
    TenantOwnedMixin,
    TimestampMixin,
    TenancyConfig,
    TenantSessionFactory,
    build_engine,
)


class Item(TenantOwnedMixin, TimestampMixin, Base):
    __tablename__ = "items"
    name: Mapped[str] = mapped_column()


engine = build_engine(settings.database_url.get_secret_value())
tenants = TenantSessionFactory(sessionmaker(engine), TenancyConfig())

with tenants.tenant_session(principal.tenant_id) as session:
    session.add(Item(name="first"))
```

Migration for a new tenant table:

```python
from papita.data.migrations import grant, enable_tenant_rls


def upgrade() -> None:
    op.create_table("items", ...)
    grant("items", "papita_app", ["SELECT", "INSERT", "UPDATE", "DELETE"])
    enable_tenant_rls("items")
```

## Key APIs

| Name | Purpose |
|---|---|
| `Base`, `TimestampMixin`, `AuditMixin`, `SoftDeleteMixin`, `TenantOwnedMixin`, `composite_fk` | Model building blocks |
| `build_engine(url, *, statement_timeout_ms=30000, application_name=None, allow_sqlite=False)` | Pre-ping pool, server-side statement timeout, application name |
| `TenancyConfig(mode, app_role="papita_app", setting_name="app.tenant_id")`, `TenancyMode.MULTI \| SINGLE_OWNER` | RLS wiring; single-owner uses one fixed tenant through the same policies |
| `TenantSessionFactory.tenant_session(tenant_id)` / `.unscoped_session(reason=...)` | Scoped sessions; unscoped requires a logged reason |
| `UnitOfWork(session, mode="commit"\|"flush")` | Transaction boundary for use cases |
| `migrations.create_app_role`, `grant`, `enable_tenant_rls`, `make_append_only` (+ `*_sql` variants) | Alembic helpers; `enable_tenant_rls` accepts `allow_shared_null_select=True` (read-only `IS NULL` shared seed rows — readable even without an active tenant — alongside strict tenant writes) and `include_partitions=True` (recursively applies RLS/policies to existing descendant `pg_inherits` partitions; future partitions still need `enable_tenant_rls` in their own revision) |
| `idempotency.idempotency_table`, `PostgresIdempotencyStore`, `purge_expired` | Idempotency in the caller's transaction |
| `outbox.outbox_table`, `OutboxWriter.add(topic, payload)`, `OutboxRelay.relay_once()` | Transactional outbox, `FOR UPDATE SKIP LOCKED` |

## Invariants

- Every table with `tenant_id` gets grants and `enable_tenant_rls` in the same revision;
  `assert_rls_coverage` fails otherwise.
- Tenant data is read and written only through `tenant_session()`. `unscoped_session` is for
  migrations, the outbox relay and audited jobs, always with a specific `reason`.
- Audit and ledger-style tables use `make_append_only`; corrections are new rows.
- Side effects that must survive a crash (emails, webhooks, events) are written with
  `OutboxWriter` in the same transaction as the domain change; publishers are idempotent on
  the event id (delivery is at least once).
- Idempotency for database effects uses `PostgresIdempotencyStore` in the same transaction.
- Migrations run as a deploy-time job with the migration role, never at app start, and never
  against a shared database without human approval.

## Extension points

- `TenancyConfig` (role, setting, mode). Outbox publishers are callables
  `Publisher = Callable[[OutboxEvent], None]`. Retention: schedule `purge_expired`.

## Verify

```bash
PAPITA_TEST_DATABASE_URL=postgresql+psycopg://<user>@127.0.0.1:5432/<db> poetry run pytest -q -m postgres
# in the app's tests: assert_rls_coverage(connection, schema="public")
```

## Common mistakes

- Filtering by `tenant_id` in application code instead of relying on RLS (do both only when
  a query must also be index-friendly; RLS stays the guarantee).
- Creating sessions from the engine directly in request code.
- Editing a merged migration; write a new revision instead.
