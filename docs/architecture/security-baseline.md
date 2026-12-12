# Security baseline

The framework is designed to enforce every control below by default. Each row names where the control is implemented and how it is verified. **Status** says what exists today: *Available* controls are implemented in this repository, *Partial* ones are implemented in part (the rest is noted), and *Planned* ones are design commitments that nothing enforces yet ([roadmap](overview.md#roadmap-and-status)).

| # | Control | Implemented in | Verified by | Status |
|---|---|---|---|---|
| S1 | Tenant isolation through RLS with `FORCE`, a `NOBYPASSRLS` app role, and unscoped sessions that must be explicit and give a reason | `papita.data.tenancy`, migrations | `assert_rls_coverage` test | Available |
| S2 | Append-only tables revoke UPDATE, DELETE and TRUNCATE from the app role, plus triggers | `make_append_only` | Integration test | Available |
| S3 | Tokens: one key and audience per purpose, an algorithm allowlist, and required claims | `papita.auth.tokens` | Unit tests | Available |
| S4 | Server-side sessions that fail closed: sliding idle, absolute cap, revocation | `papita.redis.sessions` | Unit tests (fakeredis) | Available |
| S5 | Authorization checks live database grants and never JWT role claims | `papita.auth.rbac` | Unit tests + an architecture test template | Available |
| S6 | Idempotency scoped by tenant, principal, method and route; a mismatched payload returns 409; retention | `papita.data.idempotency`, `papita.redis.idempotency` | Tests | Available |
| S7 | Rate limiting in Redis with a trusted-proxy client IP; fails closed on auth endpoints | `papita.redis.rate_limit`, `papita.web.client_ip` | Tests | Available |
| S8 | CSRF: same-origin signals on the BFF plus cookie-CSRF middleware on the API | `@papita/next-bff`, `papita.web` | Tests | Available |
| S9 | BFF proxy path confinement, byte-based body limit, no server-generated idempotency keys | `createBffProxy` | Vitest | Available |
| S10 | CSP with a nonce and `strict-dynamic`; no `unsafe-eval`; HSTS in production; `__Host-` cookies that are `Secure` by default | `@papita/next-bff`, nginx template | Vitest + header smoke test | Partial: `@papita/next-bff` available, and the generated Next.js and Vite frontends set their CSP (nonce and `strict-dynamic` for Next.js, no `unsafe-inline` scripts or styles in the Vite nginx setup); the header smoke test is planned |
| S11 | Uniform error envelope; 500s never leak internals; correlation ID on every response | `papita.web.errors` | Tests | Available |
| S12 | Log redaction of secrets, tokens and DSN passwords | `papita.core.logging` | Tests | Available |
| S13 | SSRF guard that resolves DNS, blocks private and metadata ranges, and pins the connection to the resolved IP | `papita.ai.ssrf` | Tests | Available |
| S14 | Secrets at rest encrypted with HKDF-derived keys per purpose and rotation | `papita.crypto` | Tests | Available |
| S15 | Settings fail fast on placeholder or short secrets, wildcard CORS, missing `ALLOWED_HOSTS` in production, and a missing database URL | `papita.core.settings` | Tests | Available |
| S16 | Containers: digest-pinned base images, lockfile with hashes, non-root, read-only root filesystem, dropped capabilities | Template Dockerfiles, library chart | hadolint, checkov, trivy | Partial: the library chart enforces non-root, read-only root filesystem and dropped capabilities; the template Dockerfiles pin base images by digest and run as non-root, hadolint runs in the generated CI and trivy scans release images; checkov is planned |
| S17 | Kubernetes: default-deny NetworkPolicy, no ServiceAccount token, seccomp RuntimeDefault, no `latest` tag in any environment, no `hostPath` volumes, production opt-outs fail unless announced, `/metrics` never exposed through ingress | `papita-app-lib` | `render-check.sh` template tests; kubeconform in CI; checkov (planned) | Available (checkov is planned) |
| S18 | CI: SHA-pinned actions, least-privilege permissions, explicit secrets, no `pull_request_target`, inputs passed through `env` | Reusable workflows | actionlint + zizmor | Planned (the existing `release.yml` follows these rules) |
| S19 | Secret scanning in pre-commit, on PRs and on a schedule (gitleaks plus `papita doctor secrets`) | Pre-commit, `reusable-secret-scan` | CI | Partial: `papita doctor secrets` and gitleaks (`reusable-secret-scan`) run in the generated CI, and the template's pre-commit config has the gitleaks hook; `.gitleaks.toml` and scheduled scans are planned |
| S20 | Supply chain: lockfiles committed and checked, pinned audit tools, Dependabot for every ecosystem, SBOM and provenance on images | Workflows | CI | Partial: lockfiles are committed; audit tools, Dependabot, SBOM and provenance are planned |
| S21 | Agents: core guardrail rules, vendor packs verified by hash, hook paths protected by CODEOWNERS, MCP tool classes with confirm/reason/plan-only gates | `agents/`, `papita.mcp` | `papita agents verify` | Partial: rules, hash-verified packs and MCP gates available; CODEOWNERS is planned |
| S22 | Placeholders only, no local machine paths, usernames or editor settings; environment identifiers live in a secret store supported by External Secrets (for example a cloud parameter store) or in repository variables | Template + doctor | `papita doctor secrets` | Partial: `papita doctor secrets` runs in the generated CI (through `reusable-secret-scan`); the template ships placeholders only |
