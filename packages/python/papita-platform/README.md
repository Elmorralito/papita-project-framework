# papita-platform

Secure building blocks for FastAPI services on Kubernetes and Proxmox VE. Import name: `papita`.
Python `>=3.12` (apps run on 3.14). Optional features are extras, so a service only
installs what it uses.

| Module | Extra | What it gives you |
|---|---|---|
| `papita.core` | — | error hierarchy + envelope, request context, redacting JSON logging, hardened settings, signed cursors, search parser, idempotency contract |
| `papita.web` | `fastapi`, `metrics` | `create_app()` with correlation ids, body limit, security headers, trusted hosts, CORS, cookie CSRF, metrics, `/health/{live,ready}`, envelope error handlers, `IdempotencyKey` / `ClientIp` dependencies |
| `papita.data` | `sqlalchemy`, `postgres` | declarative base + mixins, composite tenant keys, RLS tenant sessions (multi or single-owner), unit of work, RLS / append-only migration ops, Postgres idempotency store, transactional outbox |
| `papita.auth` | `auth` | purpose-scoped JWTs with an algorithm allowlist, Argon2 passwords, OIDC ID-token verification + PKCE, a permission catalog and an `Authorizer` that checks live database grants |
| `papita.crypto` | `crypto` | `KeyRing`: HKDF-derived keys with MultiFernet rotation and a generic `DecryptionError` |
| `papita.redis` | `redis` | key builder, versioned cache, Lua sliding-window rate limiter, idempotency store, sessions with idle + absolute expiry that fail closed |
| `papita.plugins` | — | allowlisted entry-point plugin registry with manifests, ingestion runner, dead-letter sink, payload redaction |
| `papita.ai` | `ai` | AI adapter registry (OpenAI-compatible, Ollama), retry policy, SSRF guard that resolves DNS and pins connections, advisory results that need explicit acceptance, sidecar auth |
| `papita.jobs` | `hatchet` (optional) | polling worker with jittered backoff, outbox relay loop, Hatchet adapter with per-tenant concurrency |
| `papita.mcp` | `mcp` | MCP tool classes and registry, argument redaction, immutable plans, human approval grants, hash-chained audit log |
| `papita.testing` | — | architecture (layer import) assertions, RLS coverage assertion, unsafe-route policy assertion, pytest fixtures (`postgres_url`, `platform_settings`) |
| `papita.cli` | — | `papita doctor secrets`, `papita doctor project`, `papita hub-snippets`, `papita versions`, `papita release`, `papita agents` |
| `papita.agent_pack` | — | package data for `papita agents`: guardrails and rules, per-component guides and rules, workflow skills, pre/post tool hooks ([agent layer](../../../docs/architecture/agents.md)) |

```python
from papita.core.settings import PlatformSettings
from papita.web import create_app

app = create_app(PlatformSettings(), routers=[items_router])
```

## Security defaults

- Errors never echo internals: unknown exceptions become `500 INTERNAL_ERROR` with a
  correlation id; validation errors return `loc`/`msg`/`type` only, never the input.
- `X-Forwarded-For` is ignored unless the peer is in `PAPITA_TRUSTED_PROXIES`.
- Hardened environments (`preprod`, `prod`) require explicit `PAPITA_ALLOWED_HOSTS`,
  enable HSTS, and `prod` refuses API docs.
- Tenant sessions `SET LOCAL ROLE` a `NOBYPASSRLS` role and set the tenant per
  transaction; nothing survives into the next pooled connection.
- Settings never read `.env` files; secrets come from the environment (ESO in-cluster).

## Development

```bash
poetry install --all-extras
poetry run ruff check src tests && poetry run mypy src
PAPITA_TEST_DATABASE_URL=postgresql+psycopg://<user>@127.0.0.1:5432/<db> \
  poetry run coverage run -m pytest && poetry run coverage report
```

Without `PAPITA_TEST_DATABASE_URL` the Postgres tests start a Testcontainers database,
or skip if Docker is unavailable. Use `coverage run` rather than `pytest --cov`: the
pytest plugin entry point imports `papita` before pytest-cov starts measuring.

See [docs/architecture/backend.md](../../../docs/architecture/backend.md) for the design.
