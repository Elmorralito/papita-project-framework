# papita-project-framework

Papita Project Framework is a set of secure building blocks for FastAPI services with web frontends that run on Kubernetes. It ships versioned libraries, a Helm library chart that is hardened by default, and an agent layer that keeps AI coding assistants inside the same guardrails. Every release is one `vX.Y.Z` tag for all packages ([ADR-0012](docs/adr/0012-versioning.md)).

## What is in the repository

| Part | Path | What it gives you |
|---|---|---|
| Python platform (`papita-platform`) | [`packages/python/papita-platform/`](packages/python/papita-platform/) | Settings, logging, tenancy with Postgres RLS, auth and sessions, idempotency, rate limiting, error envelope, test helpers, and the `papita` CLI (`doctor`, `hub-snippets`, `versions`, `release`, `agents`) |
| TypeScript: `@papita/web-core` | [`packages/ts/web-core/`](packages/ts/web-core/) | API client, typed errors, idempotency keys, i18n and safe CSV helpers |
| TypeScript: `@papita/next-bff` | [`packages/ts/next-bff/`](packages/ts/next-bff/) | Hardened Next.js BFF proxy, session cookies, CSRF, CSP and safe redirects |
| TypeScript: `@papita/ui` | [`packages/ts/ui/`](packages/ts/ui/) | Accessible React primitives |
| Helm library chart (`papita-app-lib`) | [`charts/papita-app-lib/`](charts/papita-app-lib/) | Workloads, NetworkPolicies, ExternalSecrets, routing and RBAC that fail the render instead of weakening security |
| Example app chart | [`charts/papita-app-example/`](charts/papita-app-example/) | A complete consumer of the library with dev, preprod and prod overlays |
| Copier app template | [`template/`](template/) | `copier copy` generates a backend, an optional Next.js or Vite frontend, the Helm chart, Compose, deploy scripts and CI callers |
| Generated example | [`examples/minimal-app/`](examples/minimal-app/) | A rendered copy of the template, regenerated and checked in CI ([details](examples/README.md)) |
| Agent layer | [`packages/python/papita-platform/src/papita/agent_pack/`](packages/python/papita-platform/src/papita/agent_pack/) | Rules, skills and hooks installed into an app with `papita agents sync` |

## Status

The packages, charts, agent layer, CLI, the Copier app template, the reusable CI and delivery workflows (with an [example caller set](examples/github-workflows/README.md)) and the gated release workflow exist today. Planned, not yet available: publishing the chart to `oci://ghcr.io/elmorralito/charts` (use a `file://` dependency on a checkout at the tag, or `helm package` it locally), a pre-commit configuration for this repository (generated apps already get one), some reusable workflows (CodeQL, supply chain, web E2E, IaC), and the MV3 browser extension for the browser-to-CLI bridge (its native host, policy and installer exist in `packages/ts/browser-cli-bridge/`). The full list is in the [roadmap](docs/architecture/overview.md#roadmap-and-status).

## Documentation

- [Adopting the framework](docs/adopting.md)
- Guides: [adopt in an existing repository](docs/guides/adopt-existing-repo.md), [start a new project](docs/guides/new-project.md), [update to a new release](docs/guides/updating.md), [extend and customise](docs/guides/extending.md)
- [Architecture overview](docs/architecture/overview.md)
- [Releasing](docs/releasing.md)
- [Architecture decision records](docs/adr/README.md)

## License

[MIT](LICENSE). Author: [Elmorralito](https://github.com/Elmorralito).
