# Papita Project Framework: architecture overview

A platform framework for AI-driven, human-oriented applications that run on Proxmox VE (PVE) guests and Kubernetes clusters delivered by Argo CD. The framework is delivered three ways, all from one monorepo (ADR-0001):

1. **Versioned packages** that apps import.
2. **Reusable GitHub workflows and composite actions** that apps call.
3. **A Copier project template** that generates and later upgrades an app repo wired to both.

## Repository layout

```
papita-project-framework/
├── packages/
│   ├── python/papita-platform/     # one distribution, import name `papita`, optional extras (ADR-0002)
│   │   └── src/papita/
│   │       ├── core/               # settings guards, errors, logging, context, pagination (pydantic only)
│   │       ├── web/                # FastAPI app factory, middleware, error handlers, health, metrics   [fastapi]
│   │       ├── data/               # SQLAlchemy base, mixins, UoW, RLS tenancy, migrations, outbox, idempotency [sqlalchemy]
│   │       ├── auth/               # token service, OIDC verifier, API tokens, passwords, RBAC engine  [auth]
│   │       ├── redis/              # keys, versioned cache, Lua rate limiter, idempotency, sessions    [redis]
│   │       ├── plugins/            # entry-point registry, ingestion runner, dead-letter redaction
│   │       ├── ai/                 # adapter registry, retry policy, SSRF guard, advisory results     [ai]
│   │       ├── crypto/             # HKDF key ring + MultiFernet rotation                             [crypto]
│   │       ├── jobs/               # worker loop, outbox relay runner, Hatchet adapter                [hatchet]
│   │       ├── mcp/                # MCP tool classes, envelope, plan store, approvals, audit chain   [mcp]
│   │       ├── testing/            # pytest fixtures, architecture-test helpers, RLS coverage assert
│   │       └── cli/                # `papita doctor`, `hub-snippets`, `versions`, `release` (stdlib only)
│   └── ts/
│       ├── web-core/               # @papita/web-core: API client, typed errors, idempotency, i18n, query keys, safe CSV
│       ├── next-bff/               # @papita/next-bff: hardened proxy, session cookies, CSRF, safe redirects, sealed cookies, PKCE, CSP
│       ├── ui/                     # @papita/ui: token-driven React primitives + tokens.css
│       └── browser-cli-bridge/     # MV3 extension + stdlib native host (hardened, opt-in)
├── charts/papita-app-lib/          # Helm library chart, hardened by default (ADR-0009)
├── .github/
│   ├── workflows/reusable-*.yml    # workflow_call catalogue (ADR-0010)
│   ├── workflows/ci.yml            # the framework's own CI, which calls the reusable workflows (dogfood)
│   └── actions/*                   # composite actions
├── template/                       # Copier template → app repo (backend, frontend profile, chart, CI callers, agent layer)
├── agents/                         # canonical agent layer: rules, skills, hooks manifest, lock, installer (ADR-0011)
├── examples/minimal-app/           # generated from template/; CI regenerates it and fails on drift
└── docs/                           # architecture/, adr/, adopting.md, releasing.md, UPGRADING.md
```

## Dependency rules

- `papita.core` depends only on pydantic and pydantic-settings. Every other subpackage may import `core`, never each other's internals except through documented public names. An architecture test enforces this.
- `papita.data`, `papita.redis` and the others import their third-party library lazily and fail with a clear message if the extra is not installed.
- App code follows the hexagonal layering (`domain → application → infrastructure → presentation`, ADR-0003). The framework provides ports and adapters; `domain` never imports `papita.web`, `papita.data` or any framework adapter.
- The TypeScript packages follow the same rule: `next-bff` and `ui` depend on `web-core`; `web-core` has no runtime dependencies.

## Extension points (how apps differ without forking)

| Concern | Extension point | Typical choices |
|---|---|---|
| Tenancy | `TenancyConfig(mode="multi" \| "single_owner", app_role, setting_name)` | multi-tenant SaaS: `multi`; personal or single-org apps: `single_owner` |
| Identity | `IdentityProvider` port; OIDC config objects | password + any OIDC provider; social login with PKCE |
| Idempotency | `IdempotencyStore` port | Postgres when the effect is a DB write (same transaction); Redis for external effects |
| Error codes | `ErrorRegistry.register(exc, http_status, code)` | one registration per domain error type |
| RBAC | `PermissionCatalog`, `ScopeResolver` | hierarchical scopes (org → site → location) or flat tenant scope |
| Frontend | Copier `frontend_profile: next-bff \| vite-spa \| none` | BFF for server-held sessions; SPA for simpler apps |
| Plugins | entry-point groups via `PluginRegistry(group=...)` | ingestors, parsers, notification sinks |
| Helm | component dicts in values + overlays `values.<env>.yaml` | api, web, any number of workers |
| Agents | rule packs, skills and vendor packs enabled in `.papita/project.toml` | stack packs per language; optional design pack |

## Consumption and versioning

There is one SemVer line for the whole monorepo (tags `vX.Y.Z`, ADR-0012), cut by the `release` workflow ([releasing.md](../releasing.md)).

| Artifact | How apps consume it |
|---|---|
| Python | `papita-platform = { git = "https://github.com/<owner>/papita-project-framework.git", tag = "vX.Y.Z", subdirectory = "packages/python/papita-platform", extras = [...] }` |
| TypeScript | git dependency with `path:` pinned to the tag (pnpm), with npm-registry publishing as a later option |
| Helm | `oci://ghcr.io/<owner>/charts/papita-app-lib` at the same version |
| Workflows | `uses: <owner>/papita-project-framework/.github/workflows/reusable-<name>.yml@<sha>  # vX.Y.Z` |
| Template | `copier copy gh:<owner>/papita-project-framework --vcs-ref vX.Y.Z`; `copier update` to upgrade |

Detailed designs: [backend.md](backend.md), [frontend.md](frontend.md), [platform.md](platform.md), [ci.md](ci.md), [agents.md](agents.md), [security-baseline.md](security-baseline.md).
