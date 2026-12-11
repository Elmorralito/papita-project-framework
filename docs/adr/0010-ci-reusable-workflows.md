# ADR-0010: CI as reusable workflows

**Status:** Accepted

**Implementation status:** available. The quality workflows (secret scan, Actions lint, branch
sync, Trivy, Python quality and tests, Node quality, Helm check), the delivery workflows (release,
container publish, GitOps promote, Argo CD sync, HTTP smoke), their composite actions, the
framework's own `ci.yml` and an example caller set are in the repository; see the
[catalogue](../architecture/ci.md). Still planned: `reusable-codeql`, `reusable-supply-chain`,
`reusable-web-e2e`, `reusable-iac-scan`, `reusable-shell-security`, `reusable-template-drift`,
`reusable-gitops-validate` (Argo CD manifests in the GitOps repository) and IaC workflows.

## Decision

- **Ownership:** the framework owns the reusable CI, release, publish, promote and sync workflows.
  Your GitOps repository keeps the app registry, the Argo CD Applications and the cluster add-ons.
- **Pinning and permissions:** callers pin to a commit SHA with a `# vX.Y.Z` comment, and secrets
  are passed by name or kept as environment secrets. Each reusable workflow declares
  `permissions: {}` and elevates per job; `timeout-minutes` is required on every job. Framework
  code is loaded from the pinned commit (`job.workflow_sha`), and tools are installed with pinned
  versions and checksums.
- **Always-on checks:** gitleaks, Trivy fs and actionlint/zizmor run on every pull request behind
  one required `CI gate` check. SARIF upload is optional, because the GitHub plan may not support
  code scanning; every check still gates on its exit code.
- **Release path:** `reusable-release` tags only when the required checks passed on the exact
  commit (the merged pull request whose merge commit it is, or the commit itself), skips its own
  release commits and GitOps pin commits, and runs in an approval environment. Publish pushes each
  image by digest, scans and smoke tests that digest, and only then tags it (never `latest`).
- **Delivery path:** Argo CD Applications track `release/<env>` branches. `reusable-gitops-promote`
  moves an env branch to the release tag plus one digest pin commit inside a GitHub Environment
  (prod: required reviewers) and records the prod pin on `main` through a pull request.
  `reusable-argocd-sync` syncs with a project-role token kept as an environment secret and checks
  the deployed revision. All steps after the tag are `needs:` of one run; a manual deploy workflow
  covers resync and rollback.
- **Dogfooding:** the framework's own `ci.yml` calls the same reusable workflows through local
  `./.github/workflows/...` references, and its `release.yml` requires the same `CI gate` check.
