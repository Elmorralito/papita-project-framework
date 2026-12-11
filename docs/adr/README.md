# Architecture Decision Records

Format: Context, Decision, Consequences. Status is one of Proposed, Accepted or Superseded.

| ADR | Title | Status |
|---|---|---|
| [0001](0001-monorepo-hybrid-delivery.md) | Monorepo with hybrid delivery (packages + reusable workflows + Copier template) | Accepted |
| [0002](0002-python-distribution.md) | One Python distribution with extras; Python ≥3.12 for libraries, 3.14 for apps; Poetry | Accepted |
| [0003](0003-hexagonal-default.md) | Hexagonal backend enforced by architecture tests | Accepted |
| [0004](0004-tenancy-rls.md) | Tenancy through Postgres RLS, with a single-owner mode | Accepted |
| [0005](0005-error-envelope.md) | One error envelope across API, BFF and clients | Accepted |
| [0006](0006-idempotency.md) | Idempotency as a port with Postgres and Redis stores | Accepted |
| [0007](0007-auth-sessions.md) | Purpose-scoped tokens, pluggable OIDC, sessions that fail closed | Accepted |
| [0008](0008-frontend-profiles.md) | Two frontend profiles on a shared TypeScript core; pnpm | Accepted |
| [0009](0009-helm-library-chart.md) | Helm library chart that is hardened by default; GitOps via Argo CD | Accepted |
| [0010](0010-ci-reusable-workflows.md) | CI as SHA-pinned reusable workflows with explicit secrets | Accepted |
| [0011](0011-agent-layer.md) | Canonical agent layer, vendor packs installed from a lock, human gates | Accepted |
| [0012](0012-versioning.md) | One SemVer line cut by `papita release`; consumption via git tags and OCI | Accepted |
| [0013](0013-secret-exposure-policy.md) | Public-repo exposure policy | Accepted |
| [0014](0014-browser-cli-bridge.md) | Hardened browser-to-CLI bridge (opt-in) | Accepted |
