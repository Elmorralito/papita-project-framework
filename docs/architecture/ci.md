# CI/CD catalogue

The framework ships reusable GitHub Actions workflows (`.github/workflows/reusable-*.yml`) and the
composite actions they use (`.github/actions/*`). Pull requests run the full suite. A push to
`main` does not re-run those jobs: `ci.yml` only checks that the merged pull request's `CI gate`
was green. App repositories call them with

```yaml
uses: Elmorralito/papita-project-framework/.github/workflows/reusable-<name>.yml@<commit-sha> # vX.Y.Z
```

A ready-to-copy caller set lives in [`examples/github-workflows/`](../../examples/github-workflows/README.md)
(`ci.yml`, `release.yml`, `deploy.yml`). The framework's own [`ci.yml`](../../.github/workflows/ci.yml)
calls the same workflows through local references, and its [`release.yml`](../../.github/workflows/release.yml)
is described in [releasing.md](../releasing.md). Decision record: [ADR-0010](../adr/0010-ci-reusable-workflows.md).

## Status

| Workflow | Status | Purpose |
| --- | --- | --- |
| `reusable-secret-scan` | Available | gitleaks on the pushed range (or full history) plus `papita doctor secrets` |
| `reusable-actions-lint` | Available | actionlint (with shellcheck) and zizmor |
| `reusable-branch-sync` | Available | Fail a pull request that is behind its base |
| `reusable-trivy` | Available | Trivy fs or image scan gated on exit code; SARIF upload opt-in |
| `reusable-python-quality` | Available | ruff format/check, mypy, interrogate under Poetry |
| `reusable-python-tests` | Available | pytest with coverage, optional throwaway Postgres and Redis |
| `reusable-node-quality` | Available | pnpm install (frozen lockfile), build/typecheck/test scripts, audit |
| `reusable-helm-check` | Available | helm lint `--strict`, template, kubeconform with CRD schemas, per values overlay |
| `reusable-release` | Available | Gated `papita release` tag and GitHub release |
| `reusable-container-publish` | Available | Push by digest, scan and smoke test that digest, then tag; SBOM, provenance, attestation |
| `reusable-gitops-promote` | Available | Pin digests and move a `release/<env>` branch inside a GitHub Environment |
| `reusable-argocd-sync` | Available | Sync one Argo CD Application and assert health and revision (Helm path; retire with K8s) |
| `reusable-compose-check` | Available | `papita compose check` for Compose-on-Proxmox contracts |
| `reusable-compose-sync` | Available | Render a bundle and push it to a guest over SSH ForceCommand |
| `reusable-compose-drift` | Available | Read-only guest status vs `release/<env>` head |
| `reusable-compose-heal` | Available | Guest `check`: restore stopped stateless services; alert on stateful drift |
| `reusable-http-smoke` | Available | HTTPS smoke checks with retries |
| `reusable-codeql` | Planned | CodeQL matrix |
| `reusable-supply-chain` | Planned | pip-audit, dependency-review on pull requests |
| `reusable-web-e2e` | Planned | Compose + Playwright + axe |
| `reusable-iac-scan` | Planned | checkov, hadolint |
| `reusable-shell-security` | Planned | ShellCheck + Semgrep shell rules |
| `reusable-template-drift` | Available | Regenerate `examples/minimal-app` from the template and fail on diff |
| `reusable-gitops-validate` | Planned | Validate Argo CD manifests in the GitOps repository |
| IaC (Terraform/OpenTofu) workflows | Planned | plan/apply with policy checks |

## Baseline every workflow follows

- `on: workflow_call` only, top-level `permissions: {}`, and per-job permissions with a comment
  when a permission is not obvious.
- Every third-party action pinned to a full commit SHA with the version in a comment; tools
  (gitleaks, actionlint, kubeconform, helm, trivy, argocd, zizmor) installed by
  `install-tool` from `tools.lock` with a pinned version and SHA-256 per runner architecture.
- `timeout-minutes` on every job; `concurrency` on jobs that move shared state.
- Inputs and secrets reach scripts only through `env:`, are validated at the start of the job,
  and are never echoed. No `pull_request_target`, no `secrets: inherit`.
- `actions/checkout` with `persist-credentials: false`, except in the jobs that push (release,
  promote), which upload no artifacts.
- Framework code is loaded from the exact framework commit the caller pinned: each job checks out
  `repository: ${{ job.workflow_repository }}` at `ref: ${{ job.workflow_sha }}` into
  `.papita-framework` and runs `python3 -m papita.cli.main` with `PYTHONPATH` pointing at it.
  actionlint 1.7.12 does not know `job.workflow_*` yet, so `.github/actionlint.yaml` ignores exactly
  those two messages for `reusable-*.yml`.
- An extra `runs-on` input (default `ubuntu-24.04`; JSON labels for the delivery workflows) lets
  callers use self-hosted runners.

## Quality workflows

All have job permission `contents: read` and no secrets.

| Workflow | Inputs (default) | Notes |
| --- | --- | --- |
| `reusable-secret-scan` | `mode` (`git` \| `dir`), `config` (`""`), `full-history` (false), `papita-doctor` (true) | Git mode scans only the pull request, merge group or push range; new branches and other events scan full history. The config extends the caller's `config`, its `.gitleaks.toml` or the built-in rules, and always allowlists `.papita-framework/`. 15 min. |
| `reusable-actions-lint` | `zizmor-config` (`""`) | 10 min. |
| `reusable-branch-sync` | `skip-actors` (`""`) | Pull requests only. 5 min. |
| `reusable-trivy` | `scan-type` (`fs`), `target` (`.`), `scanners` (`vuln,misconfig,secret`), `severity` (`HIGH,CRITICAL`), `ignore-unfixed` (true), `skip-dirs` (`""`), `upload-sarif` (false) | Image targets need a tag or digest (`latest` is rejected); no registry login, so only anonymously pullable images. Callers grant `actions: read` and `security-events: write` for the nested SARIF job even when it is off. 20 min. |
| `reusable-python-quality` | `working-directory` (`.`), `python-version-file`, `python-version` (3.12), `poetry-version` (2.5.3), `install-args` (`--no-interaction`), `ruff-format`, `ruff-check`, `mypy` (true), `mypy-targets` (`src`), `interrogate` (false), `interrogate-targets` (`src`) | 20 min. |
| `reusable-python-tests` | the Python setup inputs, `pytest-args`, `coverage` (false), `coverage-artifact-name` (`coverage-xml`), `postgres` (false), `postgres-image`, `database-url-env` (`PAPITA_TEST_DATABASE_URL`), `database-url-scheme` (`postgresql+psycopg`), `redis` (false), `redis-image`, `redis-url-env` (`PAPITA_TEST_REDIS_URL`) | Service images must be digest-pinned. The Postgres password is random per run, masked, and passed to Docker only through the environment; containers bind to `127.0.0.1`. Coverage runs `coverage run -m pytest` and enforces the project's `fail_under`. Uploads `coverage.xml` as an artifact; no third-party upload. 30 min. |
| `reusable-node-quality` | `working-directory`, `node-version-file` (`.node-version`), `scripts` (`build`, `typecheck`, `test`, one per line), `audit` (true) | pnpm from `packageManager` through a SHA-256-pinned corepack. 20 min. |
| `reusable-helm-check` | `charts` (required), `values` (`values.yaml`), `kubernetes-version` (1.33.0), `strict` (true), `ignore-missing-schemas` (false), `release-name` (`ci`), `namespace` (`ci`) | Each line of `values` is one overlay set (comma-separated, applied in order); every chart is checked with every set. `file://` and `oci://` dependencies work. 15 min. |
| `reusable-template-drift` | `runs-on` (`ubuntu-24.04`) | Framework repository only. Runs `scripts/check-template-drift.sh`: it renders `template/` with the answers in that script and fails on any difference from `examples/minimal-app`, or when the template's chart schema is not byte-identical to the library example's. copier comes from `scripts/template-drift.requirements.txt`, installed with hashes. It then runs `scripts/check-template-matrix.sh`, which renders the answer sets the example does not cover (Next.js and Vite frontends, PostgreSQL with both tenancy modes, Redis, the `lite` profile, helm opt-in) and checks that they parse and carry the expected files. 10 min. |

Composite actions: `install-tool` (pinned, checksum-verified tools), `required-checks-gate`
(exact-commit check gate, see below), `setup-python-poetry` (Poetry in its own venv, cache keyed
on the lock file), `setup-node-pnpm` (corepack-managed pnpm, store cache).

## Delivery chain

```text
push to main
  └─ reusable-release ── plan: skip release/pin commits → versions check → plan → CI gate on this commit
       └─ release (environment: release) ── prepare commit + tag → atomic push → GitHub release
  └─ reusable-container-publish ── per image: build + push by digest → trivy <repo>@<digest>
       │                             → smoke the same digest → tag X.Y.Z and X.Y → attest
  └─ reusable-gitops-promote (environment: preprod) ── tag + pin commit → release/preprod
  └─ reusable-argocd-sync (environment: preprod) ── sync, wait healthy, revision == promote output
  └─ reusable-http-smoke
  └─ reusable-gitops-promote (environment: prod, required reviewers) ── release/prod + PR on main
  └─ reusable-argocd-sync (environment: prod) → reusable-http-smoke
manual: deploy.yml ── resolve digests behind an existing tag → promote → sync → smoke (rollback)
```

Everything after the tag runs as `needs:` in one workflow run, so an approval or a failure stops
the chain where it is. `deploy.yml` is the manual entry point for resync and rollback.

### `reusable-release`

| | |
| --- | --- |
| Inputs | `dry-run` (false), `prerelease` (false), `channel` (`rc` \| `beta` \| `alpha`), `branch` (`main`), `gate-mode` (`merged-pr` \| `commit`), `required-checks`, `ignore-checks`, `pin-commit-prefix` (`chore(gitops):`), `pin-paths` (`deploy/chart/values.*.image.yaml`), `environment` (`release`), `app-client-id` (`""`) |
| Secrets | `app-private-key` (optional) |
| Outputs | `released`, `tag`, `version` |
| Permissions | plan: `contents`, `actions`, `checks`, `statuses`, `pull-requests`: read. release: `contents: write`, in `environment` |

- HEAD is skipped when it is the release commit of a tag that points at it (`chore(release): vX.Y.Z`,
  so a pre-release's own push run does not plan the stable version) or a pin commit, which needs
  both the prefix and a diff limited to `pin-paths` (`papita gitops check-commit`).
- The gate (`required-checks-gate`) runs only when something will be tagged. `merged-pr` mode
  evaluates the pull request whose merge commit is exactly this commit; there is no fallback to
  other pull requests. Check runs of this workflow are ignored automatically.
- The App token is minted only when `app-client-id` is set, and a minting failure fails the job.
  Commit and tag are pushed with `git push --atomic`.

### `reusable-container-publish`

| | |
| --- | --- |
| Inputs | `ref` (the run's ref), `version` (required, SemVer without `v`), `images` (required, JSON array of `{name, context, dockerfile?, target?, build-args?, smoke?, smoke-args?}`), `registry` (`ghcr.io`), `namespace` (owner, lower-cased), `platforms` (`linux/amd64`), `minor-tag` (true), `trivy-severity` (`HIGH,CRITICAL`), `smoke-args`, `attest` (true) |
| Secrets | `registry-username`, `registry-password` (only for registries other than GHCR) |
| Outputs | `digests` (JSON object name → digest), `pins` (lines `name=<version>@<digest>`) |
| Permissions | build: `contents: read`, `packages: write`. attest: `id-token`, `attestations`, `packages`: write |

Images are pushed by digest only, with SBOM and max-mode provenance. Trivy scans exactly
`<repo>@<digest>`, and the opt-in smoke test runs that digest with `--network none --read-only`.
Tags (`X.Y.Z`, optionally `X.Y`) are added only afterwards with `imagetools create`. `latest` is
never pushed.

### `reusable-gitops-promote`

| | |
| --- | --- |
| Inputs | `environment` (required), `env-branch` (required, `release/<name>`), `source-ref` (required, release tag), `pins-file` (required), `pins` (required, lines `PATH=TAG@DIGEST`), `record-on-main` (`pull-request` \| `push` \| `none`), `base-branch` (`main`), `commit-prefix` (`chore(gitops):`), `app-client-id` |
| Secrets | `app-private-key` (optional) |
| Outputs | `revision` (env branch commit SHA) |
| Permissions | `contents: write`, `pull-requests: write`, in `environment`; one promotion per env branch at a time |

The env branch is a deploy pointer: it always equals the release tag plus one pin commit written
by `papita gitops pin`, and it is moved with an explicit `--force-with-lease`. Required reviewers
on the environment are the approval.

### `reusable-argocd-sync`

| | |
| --- | --- |
| Inputs | `environment` (required), `app` (required), `expected-revision`, `runs-on` (`["ubuntu-24.04"]`), `grpc-web` (false), `insecure` (false, warns), `timeout-seconds` (600), `hard-refresh` (true) |
| Secrets | `ARGOCD_SERVER`, `ARGOCD_AUTH_TOKEN`, `ARGOCD_SERVER_CA`: store them as environment secrets of `environment` |
| Permissions | none, in `environment`; one sync per Application at a time |

The argocd CLI is pinned and checksum-verified. Server and token reach it only through the
`ARGOCD_SERVER` and `ARGOCD_AUTH_TOKEN` environment variables, TLS verification stays on (a
private CA goes in `ARGOCD_SERVER_CA`), and after the sync the Application must be healthy, synced
and at `expected-revision`.

### `reusable-http-smoke`

Inputs `urls` (required, one per line, `https://` without credentials), `expect` (`200`),
`retries` (10), `delay-seconds` (6), `allow-http` (false), `runs-on`. No secrets, no permissions.

## Security model

- **Pinning:** actions by SHA, tools by version and SHA-256, service and base images by digest,
  framework workflows by commit SHA. Dependabot bumps action SHAs; `tools.lock`, the corepack
  pin and service image digests are bumped by hand.
- **Approvals:** releases and promotions run in GitHub Environments. Prod needs required
  reviewers, and its Argo CD token is an environment secret released only after approval.
- **What ships is what was checked:** releases need `CI gate` on the exact commit; images are
  scanned and smoke tested by digest before they get a tag; env branches receive the tagged
  commit, never the tip of `main`.
- **Token scope:** a GitHub App installed on the app repository only (contents and pull requests),
  minted per job and never replaced by `GITHUB_TOKEN` on failure; Argo CD project-role tokens
  limited to get and sync one Application.
- **Repository plumbing:** Dependabot (grouped minor and patch, 7-day cooldown) and `CODEOWNERS`
  on `.github/`, `charts/`, the agent hooks and the CLI. App repositories should add their
  `deploy/` directory and agent configuration.
