# Security baseline

The framework enforces every control below by default. Each row names where the control is implemented and how it is verified.

| # | Control | Implemented in | Verified by |
|---|---|---|---|
| S1 | Tenant isolation through RLS with `FORCE`, a `NOBYPASSRLS` app role, and unscoped sessions that must be explicit and give a reason | `papita.data.tenancy`, migrations | `assert_rls_coverage` test |
| S2 | Append-only tables revoke UPDATE, DELETE and TRUNCATE from the app role, plus triggers | `make_append_only` | Integration test |
| S3 | Tokens: one key and audience per purpose, an algorithm allowlist, and required claims | `papita.auth.tokens` | Unit tests |
| S4 | Server-side sessions that fail closed: sliding idle, absolute cap, revocation | `papita.redis.sessions` | Unit tests (fakeredis) |
| S5 | Authorization checks live database grants and never JWT role claims | `papita.auth.rbac` | Unit tests + an architecture test template |
| S6 | Idempotency scoped by tenant, principal, method and route; a mismatched payload returns 409; retention | `papita.data.idempotency`, `papita.redis.idempotency` | Tests |
| S7 | Rate limiting in Redis with a trusted-proxy client IP; fails closed on auth endpoints | `papita.redis.rate_limit`, `papita.web.client_ip` | Tests |
| S8 | CSRF: same-origin signals on the BFF plus cookie-CSRF middleware on the API | `@papita/next-bff`, `papita.web` | Tests |
| S9 | BFF proxy path confinement, byte-based body limit, no server-generated idempotency keys | `createBffProxy` | Vitest |
| S10 | CSP with a nonce and `strict-dynamic`; no `unsafe-eval`; HSTS in production; `__Host-` cookies that are `Secure` by default | `@papita/next-bff`, nginx template | Vitest + header smoke test |
| S11 | Uniform error envelope; 500s never leak internals; correlation ID on every response | `papita.web.errors` | Tests |
| S12 | Log redaction of secrets, tokens and DSN passwords | `papita.core.logging` | Tests |
| S13 | SSRF guard that resolves DNS, blocks private and metadata ranges, and pins the connection to the resolved IP | `papita.ai.ssrf` | Tests |
| S14 | Secrets at rest encrypted with HKDF-derived keys per purpose and rotation | `papita.crypto` | Tests |
| S15 | Settings fail fast on placeholder or short secrets, wildcard CORS, missing `ALLOWED_HOSTS` in production, and a missing database URL | `papita.core.settings` | Tests |
| S16 | Containers: digest-pinned base images, lockfile with hashes, non-root, read-only root filesystem, dropped capabilities | Template Dockerfiles, library chart | hadolint, checkov, trivy |
| S17 | Kubernetes: default-deny NetworkPolicy, no ServiceAccount token, seccomp RuntimeDefault, no `latest` tag in prod, `/metrics` never exposed through ingress | `papita-app-lib` | checkov, kubeconform, template tests |
| S18 | CI: SHA-pinned actions, least-privilege permissions, explicit secrets, no `pull_request_target`, inputs passed through `env` | Reusable workflows | actionlint + zizmor |
| S19 | Secret scanning in pre-commit, on PRs and on a schedule (gitleaks plus `papita doctor secrets`) | Pre-commit, `reusable-secret-scan` | CI |
| S20 | Supply chain: lockfiles committed and checked, pinned audit tools, Dependabot for every ecosystem, SBOM and provenance on images | Workflows | CI |
| S21 | Agents: core guardrail rules, vendor packs verified by hash, hook paths protected by CODEOWNERS, MCP tool classes with confirm/reason/plan-only gates | `agents/`, `papita.mcp` | `papita agents verify` |
| S22 | Placeholders only, no local machine paths, usernames or editor settings; environment identifiers live in SSM or repo variables | Template + doctor | `papita doctor secrets` |
