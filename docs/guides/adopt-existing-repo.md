# Adopt the framework in an existing repository

This guide moves an existing app onto the framework one layer at a time. Every step is its own
pull request, keeps the app releasable, and can be the last one: there is no point where the
app only works once all steps are done.

## Before you start

1. **Pick one release tag** `vX.Y.Z` and use it for every artifact (Python, TypeScript, chart,
   workflows). Mixing tags is not supported ([ADR-0012](../adr/0012-versioning.md)).
2. **Check the toolchain:** Python 3.12 or later, Node.js 22 or later with pnpm, Helm 3.
3. **Install the CLI** at that tag, in the backend environment or as a standalone tool:

   ```bash
   pipx install "git+https://github.com/Elmorralito/papita-project-framework.git@vX.Y.Z#subdirectory=packages/python/papita-platform"
   papita --version
   ```

   The CLI only uses the standard library. It never contacts infrastructure.
4. **Take an inventory.** For each row below, note what the app has today. This tells you which
   steps replace code and which only add guardrails.

| The app has its own… | Framework replacement | Step |
|---|---|---|
| `.env` handling, committed example configs | `.gitignore` rules, `.env.example` with names only, `papita doctor secrets` | 1 |
| CI, release or deploy workflows | reusable workflows and the [example caller set](../../examples/github-workflows/README.md) | 2 |
| AI assistant rules (`AGENTS.md`, `.cursor/rules`, `CLAUDE.md`) | agent layer (`papita agents`) | 3 |
| settings base class, error handlers, JSON logging | `papita.core`: `PlatformSettings`, `PlatformError`, `ErrorRegistry`, `configure_logging` | 4 |
| FastAPI app factory, middleware, health endpoints | `papita.web.create_app`, `HealthRegistry` | 5 |
| SQLAlchemy base, tenancy, idempotency, outbox | `papita.data` | 6 |
| API client, error parsing, BFF or cookie code | `@papita/web-core`, `@papita/next-bff`, `@papita/ui` | 7 |
| Helm templates, NetworkPolicies, ExternalSecrets | `papita-app-lib` library chart | 8 |

Keep the app's **domain code** (business rules, its own models and use cases) where it is. The
framework replaces plumbing, not product logic.

## Step 1: Hygiene

Goal: nothing secret is tracked, and the checks that keep it that way run on every change.

1. Make `.gitignore` ignore `.env` and `.env.*`, with an exception for `.env.example`.
2. Replace any tracked env or config file that holds values with a `.env.example` that lists
   **names only**.
3. If a file with real values was ever committed, removing it is not enough: rotate every value
   it contained, then decide whether to rewrite history.
4. Run the checks:

   ```bash
   papita doctor secrets --root .
   papita doctor project --root .
   ```

   `doctor project` reports missing required files (`.papita/helm.yaml`, `.gitignore`,
   `README.md`) and workflow problems. The workflow findings and the missing `.papita/helm.yaml`
   are expected at this point; they are fixed in steps 2 and 8.

**Done when** `papita doctor secrets` and gitleaks are clean.

## Step 2: CI

Goal: one required check, `CI gate`, built from the framework's reusable workflows.

1. Copy `ci.yml` from the [example caller set](../../examples/github-workflows/README.md) into
   `.github/workflows/`. Replace every `<placeholder>` and the all-zero framework SHA with the
   commit SHA of `vX.Y.Z`. Keep the `# vX.Y.Z` comment, so Dependabot can bump the pin.
2. Adjust the working directories and jobs to the repository (for example, drop the frontend job
   in an API-only app).
3. Run the new `ci.yml` **next to** the old CI until it has been green for a few pull requests.
4. Make `CI gate` the only required check on `main`, then delete the old CI workflows.
5. Replace the release and deploy workflows with `release.yml` and `deploy.yml` from the same
   caller set, and do its one-time setup: GitHub Environments with prod reviewers, the GitHub
   App, rulesets for `release/*` and `v*`, and the Argo CD tokens as environment secrets. You
   can postpone this part until step 8, when the chart exists.

**Done when** `CI gate` is the only required check and `papita doctor project` reports no
workflow findings.

## Step 3: Agent layer

Goal: AI coding assistants in the repository follow the framework's rules and hooks.

1. Move any existing assistant files out of the managed paths first (`.cursor/rules/papita/`,
   `.cursor/hooks/papita_hooks.py`, `.cursor/CLAUDE.md`), for example into
   `.cursor/rules/project/`. Project-owned files are never overwritten.
2. Run:

   ```bash
   papita agents init --root .
   papita agents list --root .
   ```

   `init` creates `.papita/project.toml` and `.cursor/AGENTS.md` if missing, then syncs.
   If you want the framework copies to replace files that sit at managed paths, re-run with
   `--adopt` (those files are overwritten).
3. Review `.papita/project.toml` (harnesses, components, issue prefix) and write the
   app-specific guidance in `.cursor/AGENTS.md`.
4. Commit the generated files and `agents.lock.json`. Add `papita agents verify` to CI, and make
   CODEOWNERS cover `.cursor/hooks*`, `.claude/settings.json` and `agents.lock.json`.

**Done when** `papita agents verify` passes in CI.

## Step 4: Backend core

Goal: settings, errors and logs follow the platform contract.

1. Add the dependency, with only the extras the app uses (full list in
   [backend.md](../architecture/backend.md)):

   ```toml
   [tool.poetry.dependencies]
   papita-platform = { git = "https://github.com/Elmorralito/papita-project-framework.git", tag = "vX.Y.Z", subdirectory = "packages/python/papita-platform", extras = ["fastapi", "sqlalchemy", "postgres"] }
   ```

2. Make the app's settings class extend `PlatformSettings` and guard secrets with
   `require_secret`, so a missing, short or placeholder secret fails at startup. Outside `local`
   and `ci`, `PlatformSettings` also requires explicit `allowed_hosts`.
3. Turn domain exceptions into envelope responses by registering them in an `ErrorRegistry`
   instead of writing exception handlers. See [Extend and customise](extending.md#domain-errors).
4. Call `configure_logging()` at startup and delete the app's own JSON formatter and redaction.

**Done when** every error response has the shape
`{"error": {"error_code", "message", "details", "correlation_id"}}` and the existing tests pass.

## Step 5: Web layer

Goal: the FastAPI app is built by `create_app`, so the middleware stack is the hardened one.

1. Build the app with `create_app(settings, routers=..., health=..., error_registry=...)`.
2. Delete local middleware the framework now provides: correlation IDs, body-size limit,
   security headers, trusted hosts, CORS, cookie CSRF and metrics.
3. Move readiness checks (database, cache) into a `HealthRegistry`. The app now serves
   `/health/live` and `/health/ready`.
4. Check that CORS origins, allowed hosts and trusted proxies come from settings, never from
   code.

**Done when** the health, metrics and security-header tests pass, and a preprod deploy behaves
the same as before.

## Step 6: Data layer

Goal: Postgres access uses the framework's engine, unit of work and, for tenant data, RLS.

1. Build the engine with `build_engine(url, ...)` and wrap writes in `UnitOfWork`.
2. Move models onto `Base` and the mixins (`TimestampMixin`, `AuditMixin`, `SoftDeleteMixin`,
   `TenantOwnedMixin`). The naming convention changes constraint names, so generate the Alembic
   migration and review it before applying.
3. For unsafe endpoints, add idempotency (`PostgresIdempotencyStore` when the effect is a
   database write) and the outbox for events.
4. Enable RLS in two deploys, so each can be rolled back on its own:
   1. Add the role, grants and policies (`create_app_role`, `grant`, `enable_tenant_rls`) while
      the app still connects as the table owner.
   2. Switch the runtime to the `NOBYPASSRLS` app role through `TenantSessionFactory`.
5. Add `assert_rls_coverage` to the test suite.

**Done when** `assert_rls_coverage` passes on every tenant-owned table, and preprod has run on
the app role.

## Step 7: Frontend

Goal: the frontend talks to the API through the shared client and the chosen profile.

1. Choose the profile ([frontend.md](../architecture/frontend.md)): `next-bff` when the server
   must hold the session, `vite-spa` when the API sets the cookie itself.
2. Install the packages from the same tag:

   ```bash
   pnpm add "@papita/web-core@github:Elmorralito/papita-project-framework#vX.Y.Z&path:/packages/ts/web-core"
   pnpm add "@papita/next-bff@github:Elmorralito/papita-project-framework#vX.Y.Z&path:/packages/ts/next-bff"   # next-bff profile
   pnpm add "@papita/ui@github:Elmorralito/papita-project-framework#vX.Y.Z&path:/packages/ts/ui"               # optional
   ```

   The packages build in a `prepare` script, so list them in pnpm's `onlyBuiltDependencies`.
3. Replace the app's fetch wrapper with `createApiClient` and its error parsing with `ApiError`,
   so typed errors, correlation IDs and idempotency keys come from one place.
4. For `next-bff`, replace the app's proxy, cookie and CSP code with `createBffProxy`,
   `createAuthProxy`, the session-cookie helpers and `buildCsp`.

**Done when** the typed-error and CSRF tests pass.

## Step 8: Deploy

Goal: the chart is a thin consumer of `papita-app-lib`, and delivery runs through the
framework's workflows and Argo CD.

1. Vendor the library chart at the tag (OCI publishing is **planned**): unpack it into
   `deploy/chart/vendor/papita-app-lib/` and depend on it with a `file://` path, as described in
   [Start a new project](new-project.md#5-helm-chart).
2. Replace the app's templates with `{{- include "papita.all" . }}` and move every cluster
   specific (hosts, secret store, storage class, source ranges) into `values.<env>.yaml`
   overlays.
3. Render and compare against what runs today before switching. The library is hardened by
   default, so a workload that needs a weaker setting fails the render until it gets a named,
   per-component opt-out. See [Extend and customise](extending.md#helm-chart).
4. Add `.papita/helm.yaml` (see [platform.md](../architecture/platform.md#artifacts-the-app-repo-owns)).
5. Generate the GitOps changes and apply them through a pull request in the GitOps repository:

   ```bash
   papita hub-snippets <app> --owner <owner>
   ```

   The command prints placeholder YAML and never applies anything.
6. Finish the delivery setup from step 2 and cut the first release.

**Done when** chart lint, kubeconform and the policy checks pass, and a release reaches preprod
through the workflows.

## Tips

- Steps 4 to 6 touch request handling and data access. Run the full test suite and a preprod
  deploy after each one.
- If a step would force you to copy and modify framework code, stop and read
  [Extend and customise](extending.md) first. If it still does not fit, open a framework issue
  for an extension point instead of patching a vendored copy.
- Once adopted, follow [Update to a new framework release](updating.md) for every new tag.
