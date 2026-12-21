# Architecture Decision Records

Format: Context, Decision, Consequences. Status is one of Proposed, Accepted or Superseded. Implementation lists what of an accepted decision is in the repository today (see the [roadmap](../architecture/overview.md#roadmap-and-status)).

| ADR | Title | Status | Implementation |
|---|---|---|---|
| [0001](0001-monorepo-hybrid-delivery.md) | Monorepo with hybrid delivery (packages + reusable workflows + Copier template) | Accepted | Partial: packages, workflows and template exist; some workflows planned |
| [0002](0002-python-distribution.md) | One Python distribution with extras; Python ≥3.12 for libraries, 3.14 for apps; Poetry | Accepted | Available |
| [0003](0003-hexagonal-default.md) | Hexagonal backend enforced by architecture tests | Accepted | Available |
| [0004](0004-tenancy-rls.md) | Tenancy through Postgres RLS, with a single-owner mode | Accepted | Available |
| [0005](0005-error-envelope.md) | One error envelope across API, BFF and clients | Accepted | Available |
| [0006](0006-idempotency.md) | Idempotency as a port with Postgres and Redis stores | Accepted | Available |
| [0007](0007-auth-sessions.md) | Purpose-scoped tokens, pluggable OIDC, sessions that fail closed | Accepted | Available |
| [0008](0008-frontend-profiles.md) | Two frontend profiles on a shared TypeScript core; pnpm | Accepted | Partial: shared packages and both profile templates exist |
| [0009](0009-helm-library-chart.md) | Helm library chart that is hardened by default; GitOps via Argo CD | Accepted | Available; OCI publishing planned |
| [0010](0010-ci-reusable-workflows.md) | CI as SHA-pinned reusable workflows with explicit secrets | Accepted | Planned |
| [0011](0011-agent-layer.md) | Canonical agent layer, vendor packs installed from a lock, human gates | Accepted | Available |
| [0012](0012-versioning.md) | One SemVer line cut by `papita release`; consumption via git tags and OCI | Accepted | Partial: release and git tags; OCI planned |
| [0013](0013-secret-exposure-policy.md) | Public-repo exposure policy | Accepted | Partial: `papita doctor secrets` and gitleaks in CI and the template's pre-commit; `.gitleaks.toml` and the weekly full-history run planned |
| [0014](0014-browser-cli-bridge.md) | Hardened browser-to-CLI bridge (opt-in) | Accepted | Partial: native host, policy and installer; MV3 extension planned |
| [0015](0015-compose-on-proxmox.md) | Compose-on-Proxmox delivery target; Helm stays opt-in | Accepted | Partial: contract, CLI, Copier target and reconcile script; reusable workflows and release gated |
