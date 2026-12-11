# ADR-0004: Tenancy through Postgres RLS

**Status:** Accepted

## Context

- Filtering by `owner_id` in application code leaks data the first time a query forgets the filter.
- Row-level security (RLS) in the database closes that gap, but only if every tenant table has a policy and sessions never run as a role that bypasses RLS (a table owner or superuser login).

## Decision

- **Default isolation:** `TenancyConfig(mode="rls")` is the default. Tenant tables use `TenantOwnedMixin`, which gives a composite primary key `(tenant_id, id)` and composite foreign keys.
- **Per-transaction binding:** each transaction runs `SET LOCAL ROLE <app_role>` (a `NOLOGIN NOBYPASSRLS` role) followed by `set_config('<setting>', tenant, true)`. The binding is applied again after every rollback.
- **Single-owner mode:** `mode="single-owner"` uses the same machinery, with the owner id acting as the tenant id, so single-user apps get database isolation without changing their domain model.
- **Unscoped access:** sessions without a tenant come only from `unscoped_session(reason=...)`. The reason is logged, and the allowed call sites are listed in an allowlist test.
- **Migrations:** policies are created with `enable_tenant_rls()`. The `assert_rls_coverage()` test fails the build when any table with a `tenant_id` column lacks RLS.

## Consequences

- The app's database role in production must not be a superuser. The template documents a separate migration role and runtime role.
