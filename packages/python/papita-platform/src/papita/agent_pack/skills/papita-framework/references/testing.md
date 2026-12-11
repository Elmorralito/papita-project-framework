# `papita.testing`

Ships with `papita-platform` and registers a pytest plugin automatically. Assertions that
keep every app on the platform contract.

## Use it for

- Architecture tests: inward-only imports between hexagonal layers.
- RLS coverage: every tenant table has RLS enabled, forced and a policy.
- Route policy: every unsafe route requires the idempotency dependency.
- Real PostgreSQL in tests (`postgres_url` fixture) and settings for the `ci` environment.

## Quick start

```python
from pathlib import Path
from papita.testing import assert_layer_imports
from papita.testing.routes import assert_unsafe_routes_use_dependency
from papita.testing.rls import assert_rls_coverage
from papita.web import idempotency_key


def test_layers() -> None:
    assert_layer_imports(Path("src/demo"), "demo")


def test_unsafe_routes_need_idempotency(app) -> None:
    assert_unsafe_routes_use_dependency(app, idempotency_key, allow={"/api/v1/auth/login"})


@pytest.mark.postgres
def test_rls_coverage(migrated_connection) -> None:
    assert_rls_coverage(migrated_connection, schema="public")
```

## Key APIs

| Name | Purpose |
|---|---|
| `assert_layer_imports(root, package, *, layers=("domain","application","infrastructure","presentation"))` | Each layer imports only layers before it; `domain` also may not import frameworks or I/O libraries |
| `assert_no_imports(root, package, forbidden)` | Custom forbidden-import maps |
| `assert_unsafe_routes_use_dependency(app, dependency, *, allow=())` | POST/PUT/PATCH/DELETE must depend on `dependency` |
| `assert_rls_coverage(connection, *, schema, tenant_column="tenant_id", exempt=())` | RLS enabled, forced and with a policy |
| fixtures `postgres_url`, `platform_settings` | `PAPITA_TEST_DATABASE_URL` or Testcontainers; skips when neither is available |

## Invariants

- The three platform tests (layers, RLS coverage, route policy) stay in every app and stay
  green. Exemptions are explicit lists with a reason in a comment.
- SQL, RLS and migrations are tested against real PostgreSQL, never mocks.
- Security regressions get a test: cross-tenant read and write, missing idempotency key, CSRF
  without an origin, oversized body, error body without internals.
- Credential-shaped test values are built at runtime, and fixtures use documentation IPs and
  domains.

## Verify

```bash
poetry run coverage run -m pytest && poetry run coverage report
```

Use `coverage run` rather than `pytest --cov`: the plugin imports `papita` before pytest-cov
starts measuring.

## Common mistakes

- Weakening an assertion to make a failing test pass; fix the cause.
- Adding a route to `allow` to silence the policy test without explaining why.
