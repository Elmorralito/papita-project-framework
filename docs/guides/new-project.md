# Start a new project

This guide creates an app repository on the framework from an empty directory.

> **Shortcut:** the Copier template generates this layout in one step, and `copier update` keeps it
> current:
>
> ```bash
> copier copy --vcs-ref vX.Y.Z gh:Elmorralito/papita-project-framework <app-dir>
> ```
>
> The sections below explain each part. Follow them by hand only when you do not use the template.

## 1. Decide before you start

| Decision | Options | Where it is configured |
|---|---|---|
| Framework release | one tag `vX.Y.Z` for every artifact | dependencies, chart, workflow SHAs |
| Tenancy | `multi` (tenants share tables, isolated by Postgres RLS) or `single_owner` | `TenancyConfig` |
| Frontend profile | `next-bff`, `vite-spa` or none ([frontend.md](../architecture/frontend.md)) | `frontend/` |
| Backend extras | `fastapi`, `metrics`, `sqlalchemy`, `postgres`, `auth`, `redis`, `ai`, `crypto`, `mcp`, `hatchet` | `backend/pyproject.toml` |
| Architecture | hexagonal four layers ([ADR-0003](../adr/0003-hexagonal-default.md)); the template offers no other layout yet | `backend/src/<package>/` |

Toolchain: Python 3.12 or later, Node.js 22 or later with pnpm, Helm 3, and the `papita` CLI:

```bash
pipx install "git+https://github.com/Elmorralito/papita-project-framework.git@vX.Y.Z#subdirectory=packages/python/papita-platform"
```

## 2. Repository skeleton

```text
<app>/
├── .github/workflows/          # ci.yml, release.yml, deploy.yml from the example caller set
├── .papita/
│   ├── helm.yaml               # deploy contract (step 5)
│   └── project.toml            # agent layer settings (written by `papita agents init`)
├── backend/
│   ├── pyproject.toml
│   ├── src/<package>/
│   │   ├── domain/             # pure Python: entities, value objects, domain errors
│   │   ├── application/        # ports (Protocols) and use cases
│   │   ├── infrastructure/     # adapters, mostly thin wrappers over papita.*
│   │   └── presentation/       # FastAPI routers; providers/<feature>.py does the wiring
│   └── tests/
├── frontend/                   # optional
├── deploy/chart/               # Helm chart built on papita-app-lib
├── .env.example                # variable names only
├── .gitignore
└── README.md
```

Start with the hygiene files, so nothing secret can be committed from the first commit on:

- `.gitignore` ignores `.env` and `.env.*` (except `.env.example`), `deploy/chart/charts/`, and
  the usual build output.
- `.env.example` lists variable names with empty values.
- The template generates `SECURITY.md`, `.github/CODEOWNERS`, Dependabot and a pre-commit configuration
  (gitleaks, ruff, shellcheck). By hand, add them; `papita doctor project` warns when they are missing.

## 3. Backend

1. Declare the dependency with only the extras you need:

   ```toml
   [tool.poetry.dependencies]
   python = ">=3.12,<4"
   papita-platform = { git = "https://github.com/Elmorralito/papita-project-framework.git", tag = "vX.Y.Z", subdirectory = "packages/python/papita-platform", extras = ["fastapi", "sqlalchemy", "postgres"] }
   ```

   With PEP 621 tooling (uv, pip), the equivalent is
   `"papita-platform[fastapi,sqlalchemy,postgres] @ git+https://github.com/Elmorralito/papita-project-framework.git@vX.Y.Z#subdirectory=packages/python/papita-platform"`.

2. Write the settings, register domain errors and health checks, and build the app:

   ```python
   from fastapi import APIRouter
   from pydantic import SecretStr, field_validator
   from pydantic_settings import SettingsConfigDict

   from papita.core import ErrorRegistry, PlatformSettings
   from papita.core.settings import require_secret
   from papita.web import HealthRegistry, create_app


   class AppSettings(PlatformSettings):
       model_config = SettingsConfigDict(env_prefix="MYAPP_", extra="ignore")

       database_url: SecretStr
       session_secret: SecretStr

       @field_validator("session_secret")
       @classmethod
       def _secret(cls, value: SecretStr) -> SecretStr:
           return require_secret(value, name="session_secret")


   class InvoiceAlreadyPaid(Exception):
       """Domain error; lives in domain/."""


   errors = ErrorRegistry()
   errors.register(InvoiceAlreadyPaid, http_status=409, code="INVOICE_ALREADY_PAID")

   health = HealthRegistry()
   health.add("database", lambda: None)  # replace with a real check that raises on failure

   router = APIRouter(prefix="/invoices")

   app = create_app(AppSettings(), routers=[router], health=health, error_registry=errors)
   ```

   What you get without writing it: startup fails on a missing, short or placeholder secret;
   outside `local` and `ci` it fails without explicit `allowed_hosts`; errors use the standard
   envelope; `/health/live` and `/health/ready` exist; the hardened middleware stack is
   installed ([backend.md](../architecture/backend.md#papitaweb-extra-fastapi)).

3. Keep the layers honest with the architecture test that ships with the framework:

   ```python
   from pathlib import Path

   from papita.testing.architecture import assert_layer_imports


   def test_layers() -> None:
       assert_layer_imports(Path(__file__).parents[1] / "src" / "<package>", "<package>")
   ```

   It fails when a layer imports an outer one, when `domain/` imports a framework or I/O
   library, and when a layer directory holds no Python file (a wrong path would otherwise pass).

4. For tenant data, use `TenancyConfig`, `TenantSessionFactory` and the migration helpers
   (`create_app_role`, `grant`, `enable_tenant_rls`) from the first migration, and add
   `assert_rls_coverage` to the tests. Adding RLS from day one is much cheaper than adding it
   to a live database.

## 4. Frontend (optional)

Install the packages from the same tag, and list them in pnpm's `onlyBuiltDependencies`
(they build in a `prepare` script):

```bash
cd frontend
pnpm add "@papita/web-core@github:Elmorralito/papita-project-framework#vX.Y.Z&path:/packages/ts/web-core"
pnpm add "@papita/ui@github:Elmorralito/papita-project-framework#vX.Y.Z&path:/packages/ts/ui"
pnpm add "@papita/next-bff@github:Elmorralito/papita-project-framework#vX.Y.Z&path:/packages/ts/next-bff"   # next-bff profile only
```

Talk to the API only through `createApiClient` from `@papita/web-core`. For the `next-bff`
profile, the browser talks only to Next.js: build the API proxy with `createBffProxy`, the
route guard with `createAuthProxy`, and the CSP with `buildCsp`. Keep domain logic in the
backend; the frontend presents it.

## 5. Helm chart

The template runs `scripts/vendor-chart.sh`, which vendors the library chart at the pinned version. Until
the chart is published to an OCI registry (**planned**), vendor it by hand from the release tag:

```bash
git clone --depth 1 --branch vX.Y.Z https://github.com/Elmorralito/papita-project-framework.git <framework-checkout>
mkdir -p deploy/chart/vendor
cp -R <framework-checkout>/charts/papita-app-lib deploy/chart/vendor/papita-app-lib
```

`deploy/chart/Chart.yaml`:

```yaml
apiVersion: v2
name: <app>
type: application
version: 0.1.0
appVersion: "0.1.0"
dependencies:
  - name: papita-app-lib
    version: X.Y.Z
    repository: file://vendor/papita-app-lib
```

`deploy/chart/templates/all.yaml` renders the whole release, and `templates/NOTES.txt` lists
every opt-out:

```yaml
{{- include "papita.all" . }}
```

```yaml
{{ include "papita.notes" . }}
```

Then:

1. Start `values.yaml` from the example chart's
   [`values.yaml`](../../charts/papita-app-example/values.yaml), keep only the components you
   run (`api`, `web`, workers, jobs), and add `values.preprod.yaml` and `values.prod.yaml`
   overlays for everything cluster specific.
2. Run `helm dependency update deploy/chart`, commit `Chart.lock` and the `vendor/` copy, and
   keep `deploy/chart/charts/` ignored.
3. Check the render: `helm lint deploy/chart` and
   `helm template <app> deploy/chart -f deploy/chart/values.prod.yaml`.
4. Write `.papita/helm.yaml`. `client_id`, `namespace` and `release` must match the app
   registry in your GitOps repository, and `chart.path` must be under `deploy/`
   ([platform.md](../architecture/platform.md#artifacts-the-app-repo-owns)):

   ```yaml
   client_id: <client_id>
   namespace: <app>
   release: <app>
   chart:
     path: deploy/chart
   ```

## 6. CI and delivery

1. Copy `ci.yml`, `release.yml` and `deploy.yml` from the
   [example caller set](../../examples/github-workflows/README.md). Replace the placeholders,
   and pin the framework workflows to the commit SHA of `vX.Y.Z` with a `# vX.Y.Z` comment.
2. Do the one-time setup listed there: the `CI gate` required check, the `release`, `preprod`
   and `prod` GitHub Environments (prod with required reviewers), the GitHub App, the rulesets
   for `release/*` and `v*`, the Argo CD tokens as environment secrets, and the smoke URLs.
3. Generate the Argo CD AppProjects and Applications, review them, and apply them through a pull
   request in the GitOps repository:

   ```bash
   papita hub-snippets <app> --owner <owner>
   ```

## 7. Agent layer

```bash
papita agents init --root .
papita agents verify --root .
```

Edit `.papita/project.toml` (harnesses, components, issue prefix) and put the app-specific
guidance in `.cursor/AGENTS.md`. Commit everything `init` wrote, including `agents.lock.json`,
and run `papita agents verify` in CI.

## 8. Ready for the first release

- [ ] `papita doctor project --root .` and `papita doctor secrets --root .` are clean.
- [ ] Backend tests, the architecture test and, for tenant data, `assert_rls_coverage` pass.
- [ ] `helm lint` and the render of every overlay pass.
- [ ] `CI gate` is green and is the only required check on `main`.
- [ ] `papita agents verify` passes.
- [ ] The GitOps pull request with the Argo CD Applications is merged.

Merge to `main`. The release workflow tags `vX.Y.Z` of your app, publishes the images by
digest, promotes and syncs preprod, and waits for the prod approval.
