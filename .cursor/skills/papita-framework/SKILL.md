---
name: papita-framework
description: >-
  How to use the Papita framework components in this repository: which package provides
  what, the invariants each one enforces, extension points, and how to verify changes. Use
  when writing or reviewing code that imports papita.* or @papita/*, editing charts, values
  or workflows, adding routes, models, migrations, jobs, MCP tools or AI calls, or when
  unsure whether the framework already provides something.
---

# Papita framework

The framework is AI-driven and human-oriented: agents do the work inside guardrails, and
humans approve anything destructive, irreversible or shared.

## Workflow

1. **Find the component.** Use the index below. If the task spans several, read each guide.
2. **Read its guide** (`references/<component>.md`) before writing code. Prefer the
   framework API over a hand-rolled version; if something is missing, use an extension point
   and say so rather than forking framework code.
3. **Follow the invariants.** The matching rule in `.cursor/rules/papita/components/` is the
   binding short form; the guardrails in `.cursor/rules/papita/core/` always apply.
4. **Verify.** Run the commands in the guide's *Verify* section and the platform checks:

   ```bash
   papita doctor secrets && papita doctor project && papita versions check
   ```

5. **Report** what you changed, the commands you ran with their results, and anything that
   needs a human decision (approval gates, exemptions, follow-ups).

## Components in this repository

| Component | What it gives you | Guide |
|---|---|---|
| `papita.core` | Settings guards, error envelope and registry, context, redacting logs, cursors, search | [references/core.md](references/core.md) |
| `papita.web` | FastAPI app factory, security middleware, envelope handlers, health, metrics | [references/web.md](references/web.md) |
| `papita.data` | SQLAlchemy base and mixins, RLS tenancy, unit of work, migrations, idempotency, outbox | [references/data.md](references/data.md) |
| `papita.auth` | Purpose-scoped tokens, OIDC verification, API tokens, passwords, live-grant RBAC | [references/auth.md](references/auth.md) |
| `papita.redis` | Key builder, versioned cache, rate limiter, idempotency store, fail-closed sessions | [references/redis.md](references/redis.md) |
| `papita.crypto` | HKDF-derived Fernet key ring with rotation for secrets at rest | [references/crypto.md](references/crypto.md) |
| `papita.plugins` | Entry-point plugin registry with allowlists, ingestion runner, redacted dead letters | [references/plugins.md](references/plugins.md) |
| `papita.ai` | Model adapters, retry policy, SSRF guard, advisory results, sidecar auth | [references/ai.md](references/ai.md) |
| `papita.jobs` | Polling worker, outbox relay runner, orchestrator adapter | [references/jobs.md](references/jobs.md) |
| `papita.mcp` | MCP tool classes, envelopes, plans, human approval, hash-chained audit log | [references/mcp.md](references/mcp.md) |
| `papita.testing` | Architecture, RLS-coverage and route-policy assertions; pytest fixtures | [references/testing.md](references/testing.md) |
| `papita CLI` | doctor secrets/project, hub-snippets, gitops pin/check-commit, versions, release, agents | [references/cli.md](references/cli.md) |
| `Versioning and releases` | One SemVer line, Conventional Commits, papita release, the release workflow | [references/release.md](references/release.md) |
| `CI workflows` | Workflow hygiene: SHA pins, least privilege, no untrusted expressions, scanners | [references/ci.md](references/ci.md) |
| `@papita/web-core` | API client, typed errors, idempotency keys, query keys, i18n, safe CSV, tokens | [references/web-core.md](references/web-core.md) |
| `Design and UX (Impeccable-aligned)` | Impeccable standard pack aligned to framework tokens, primitives, CSP and UX heuristics | [references/design.md](references/design.md) |
| `papita-app-lib chart` | Hardened-by-default Helm library chart, values contract, render checks | [references/helm.md](references/helm.md) |

## Picking the right building block

| Need | Use |
|---|---|
| Service config, secrets, errors | `papita.core` settings and errors |
| HTTP API | `papita.web.create_app` + routers that call use cases |
| Tenant data | `papita.data` models + `tenant_session()` + RLS migrations |
| Retry-safe writes | `IdempotencyKey` + `PostgresIdempotencyStore` (DB effects) or the Redis store (cache-only effects) |
| Side effects after commit | `OutboxWriter` + `OutboxRelay` (run by `papita.jobs`) |
| Login, tokens, permissions | `papita.auth` |
| Caching, rate limits, sessions | `papita.redis` |
| Encrypting secrets at rest | `papita.crypto` key ring |
| Pluggable integrations | `papita.plugins` |
| Model calls | `papita.ai` adapters; results are `AdvisoryResult` |
| Background work | `papita.jobs` |
| Agent tools over infrastructure | `papita.mcp` (plan → approve → apply) |
| Browser data access | `@papita/web-core` client, or `@papita/next-bff` for the BFF profile |
| UI primitives | `@papita/ui` |
| Kubernetes deploy | an app chart depending on `papita-app-lib` |

## Guardrails that matter most here

- Ask a human before commits, pushes, tags, deploys, migrations on shared databases,
  workflow or deploy edits, and WRITE or DESTRUCTIVE MCP tools.
- Never read `.env*` (except examples), `mcp.json`, kubeconfigs, keys, `*.tfvars` or
  `*.tfstate`; never write real IPs, hostnames, emails or account ids.
- AI output is advisory: no model result finalizes a business action without a human or a
  deterministic rule.
