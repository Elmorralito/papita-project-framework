# ADR-0010: CI as reusable workflows

**Status:** Accepted

## Decision

- **Ownership:** the framework owns the reusable CI, release, publish and helm-check workflows. The terraform hub keeps the client registry, the Argo CD Applications and the cluster add-ons.
- **Pinning and permissions:** callers pin to a commit SHA with a `# vX.Y.Z` comment, and secrets are passed by name. Each reusable workflow declares the minimal `permissions`, and `timeout-minutes` is required on every job.
- **Always-on checks:** gitleaks, trivy fs, actionlint/zizmor and shell-security run on every PR. SARIF upload is optional, because the GitHub plan may not support code scanning; every check still gates on its exit code.
- **Release path:** `reusable-release` checks that the merged PR's required checks passed, tags with `papita release` (major bumps capped at minor while the version is 0.x), then dispatches the publish workflow. Publish builds the image, runs a Trivy gate and a smoke test, pushes with SBOM and provenance, and opens a GitOps bump PR pinned to the image digest using a GitHub App token.
- **Dogfooding:** the framework's own `ci.yml` calls the same reusable workflows, using local `./.github/workflows/...` references.
