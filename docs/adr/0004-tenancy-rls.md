# ADR-0004: Tenancy through Postgres RLS

**Status:** Accepted

## Context

- Filtering by `owner_id` in application code leaks data the first time a query forgets the filter.
- Row-level security (RLS) in the database closes that gap, but only if every tenant table has a policy and sessions never run as a role that bypasses RLS (a table owner or superuser login).

## Decision

- **Default isolation:** `TenancyConfig(mode="multi")` (`TenancyMode.MULTI`) is the default: the tenant comes from each request. Tenant tables use `TenantOwnedMixin`, which gives a composite primary key `(tenant_id, id)` and composite foreign keys.
- **Per-transaction binding:** each transaction runs `SET LOCAL ROLE <app_role>` (a `NOLOGIN NOBYPASSRLS` role) followed by `set_config('<setting>', tenant, true)`. Tenant sessions apply it from an `after_begin` listener, so every new transaction, including the one after a rollback, is bound again.
- **Single-owner mode:** `mode="single_owner"` (`TenancyMode.SINGLE_OWNER`) uses the same machinery with one fixed tenant id, so single-user apps get database isolation without changing their domain model.
- **Unscoped access:** sessions without a tenant come only from `unscoped_session(reason=...)`. The reason is logged. Restricting which call sites may open one (for example with an allowlist test) is the application's responsibility; the framework does not enforce it.
- **Migrations:** the app role is created with `create_app_role()`, which refuses an existing role of that name that is a superuser or has `BYPASSRLS`. Policies are created with `enable_tenant_rls()`. The `assert_rls_coverage()` test fails the build when any table with a `tenant_id` column lacks ENABLE or FORCE RLS or a policy for the app role that references `tenant_id`, when a permissive policy that applies to the app role or `PUBLIC` has a `USING` or `WITH CHECK` expression that does not reference `tenant_id` (permissive policies are OR-ed, so one such policy opens every tenant's rows), and when it finds no such table at all.

## Consequences

- The app's database role in production must not be a superuser. The template documents a separate migration role and runtime role.
