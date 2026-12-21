# Papita Project Framework: architecture overview

A platform framework for AI-driven, human-oriented applications that run on Kubernetes clusters delivered by Argo CD, on any infrastructure (for example Proxmox VE guests). The framework is delivered three ways, all from one monorepo (ADR-0001):

1. **Versioned packages** that apps import.
2. **Reusable GitHub workflows and composite actions** that apps call.
3. **A Copier project template** that generates and later upgrades an app repo wired to both.

The packages, the Helm library chart, the agent layer, the reusable workflows and the Copier template exist today; see [Roadmap and status](#roadmap-and-status) for what is still planned.

## Repository layout

Entries marked `(planned)` are part of the design but not in the repository yet.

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
│       ├── web-data/               # @papita/web-data: zod schemas (error envelope, cursor pages, decimals), TanStack Query defaults, idempotent mutations
│       ├── openapi-typegen/        # @papita/openapi-typegen: OpenAPI → TypeScript types with a `--check` drift gate (TypeScript 5 pinned locally)
│       └── browser-cli-bridge/     # native host, policy and installer for the opt-in browser-to-CLI bridge (ADR-0014); MV3 extension planned
├── charts/
│   ├── papita-app-lib/             # Helm library chart, hardened by default (ADR-0009)
│   └── papita-app-example/         # example app chart and overlays, exercised by tests/render-check.sh
├── .github/
│   ├── workflows/release.yml       # dispatched release gated on CI: stamp versions, changelog, tag, GitHub release
│   ├── workflows/reusable-*.yml    # workflow_call catalogue: quality, release, publish, promote, sync, smoke (ADR-0010)
│   ├── workflows/ci.yml            # the framework's own CI, which calls the reusable workflows (dogfood)
│   ├── actions/*                   # composite actions: install-tool, required-checks-gate, setup-python-poetry, setup-node-pnpm
│   └── dependabot.yml, CODEOWNERS
├── template/                       # Copier template → app repo (backend, frontend profile, chart, Compose, deploy scripts, CI callers)
├── examples/github-workflows/      # caller set to copy into an app repo: ci.yml, release.yml, deploy.yml
├── examples/minimal-app/           # generated from template/; CI regenerates it and fails on drift
└── docs/                           # architecture/, adr/, guides/, adopting.md, releasing.md, UPGRADING.md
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
| Identity | `OidcProviderConfig`, `OidcIdTokenVerifier`, `TokenService` | password + any OIDC provider; social login with PKCE |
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
| Python | `papita-platform = { git = "https://github.com/Elmorralito/papita-project-framework.git", tag = "vX.Y.Z", subdirectory = "packages/python/papita-platform", extras = [...] }` |
| TypeScript | git dependency with `path:` pinned to the tag (pnpm), with npm-registry publishing as a later option |
| Helm | Today: a `file://` dependency on `charts/papita-app-lib` from a checkout at the tag, or a locally built `helm package` archive. Planned: `oci://ghcr.io/elmorralito/charts/papita-app-lib` at the same version (not published yet) |
| Workflows | `uses: Elmorralito/papita-project-framework/.github/workflows/reusable-<name>.yml@<sha>  # vX.Y.Z` |
| Template | `copier copy --vcs-ref vX.Y.Z gh:Elmorralito/papita-project-framework <app-dir>`; `copier update --vcs-ref vX.Y.Z` to upgrade |

## Roadmap and status

| Area | Status | Where |
|---|---|---|
| Python package `papita-platform` (core, web, data, auth, redis, plugins, ai, crypto, jobs, mcp, testing, cli) | Available | `packages/python/papita-platform/` |
| TypeScript packages `@papita/web-core`, `@papita/next-bff`, `@papita/ui` | Available | `packages/ts/` |
| Helm library chart and example app chart, offline render checks | Available | `charts/` |
| Agent layer (rules, skills, hooks, `papita agents`) | Available | `packages/python/papita-platform/src/papita/agent_pack/` |
| CLI: `papita doctor`, `hub-snippets`, `gitops`, `versions`, `release`, `agents` | Available | `packages/python/papita-platform/src/papita/cli/` |
| Release workflow (one tag for every manifest), gated on the `CI gate` check | Available | `.github/workflows/release.yml`, [releasing.md](../releasing.md) |
| Helm chart published to `oci://ghcr.io/elmorralito/charts` | Planned | ADR-0009, ADR-0012 |
| Gateway API private edge as an alternative to ingress-nginx for LAN access | Planned | ADR-0009, [platform.md](platform.md) |
| Reusable quality and delivery workflows, composite actions, the framework's own `ci.yml`, example caller set | Available | [ci.md](ci.md), ADR-0010, `examples/github-workflows/` |
| Reusable CodeQL, supply-chain, web E2E, IaC scan, shell security, GitOps validate and IaC workflows | Planned | [ci.md](ci.md#status) |
| Copier template, `examples/minimal-app`, template drift check | Available | ADR-0001, [adopting.md](../adopting.md), [examples](../../examples/README.md) |
| Compose-on-Proxmox contract, CLI, Copier `deploy_target`, guest reconcile | Partial; reusable workflows and release gated | [ADR-0015](../adr/0015-compose-on-proxmox.md), [deploy-compose-pve.md](../guides/deploy-compose-pve.md) |
| Container recipes, Compose, guarded local deploy script (in the template) | Available; the framework's CI does not build the images or run Compose | [platform.md](platform.md) |
| Dependabot and CODEOWNERS | Available (this repo) | `.github/` |
| Pre-commit base, Dependabot and CODEOWNERS for apps (in the template); `.gitleaks.toml` | Available; `.gitleaks.toml` planned | [ci.md](ci.md), ADR-0013 |
| kubeconform on rendered charts in CI (`reusable-helm-check`); checkov | Available; checkov planned | [platform.md](platform.md) |
| Browser-to-CLI bridge: native host, policy, consent, installer (`claude` CLI table) | Available; the MV3 extension and consent popup are planned | [ADR-0014](../adr/0014-browser-cli-bridge.md), `packages/ts/browser-cli-bridge/` |
| Zod schemas, TanStack Query defaults, idempotent mutations (`@papita/web-data`) | Available | `packages/ts/web-data/` |
| OpenAPI → TypeScript types with a drift gate (`@papita/openapi-typegen`) | Available | `packages/ts/openapi-typegen/`, [frontend.md](frontend.md) |

Detailed designs: [backend.md](backend.md), [frontend.md](frontend.md), [platform.md](platform.md), [ci.md](ci.md), [agents.md](agents.md), [security-baseline.md](security-baseline.md).
