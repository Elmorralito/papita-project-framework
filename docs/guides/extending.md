# Extend and customise the framework

Apps differ: different domains, tenancy, identity providers, workers and network needs. The
framework handles that through configuration and extension points, so an app never has to fork
or patch framework code. This guide shows where each kind of change belongs and how to make it.

## Where does the change belong?

Work down this list and stop at the first option that fits:

1. **Configuration.** A setting, a chart value or an overlay already covers it. Change the
   value in the app.
2. **Extension point.** The framework exposes a registry, a Protocol (port) or a values key for
   it. Implement or register the app's version in the app.
3. **Composition.** Wrap a framework component in an app-side adapter that adds the behaviour,
   and keep the framework component unchanged underneath.
4. **Framework change.** The need is generic, and other apps would want it too. Open a framework
   issue and add an extension point or a feature there, then upgrade the app to the release
   that ships it.

Never copy a framework module into the app and edit it, edit a vendored chart template, or
edit a managed agent file. Those changes are silently lost or reported as drift on the next
upgrade, and they bypass the tests that keep the framework's security guarantees.

| Need | Option | Where |
|---|---|---|
| New settings, secrets | extension point | subclass `PlatformSettings` |
| Domain errors as HTTP responses | extension point | `ErrorRegistry`, `PlatformError` subclasses |
| Readiness checks | extension point | `HealthRegistry.add` |
| Extra log redaction | configuration | `configure_logging(extra_rules=...)` |
| Tenancy mode, app role | configuration | `TenancyConfig` |
| Permissions, scope hierarchy | extension point | `PermissionCatalog`, `ScopeResolver` |
| Login provider | configuration | `OidcProviderConfig`, `OidcIdTokenVerifier`, `TokenService` |
| Idempotency backend | extension point | `IdempotencyStore` Protocol (Postgres and Redis stores ship) |
| Ingestors, parsers, notification sinks | extension point | `PluginRegistry` with entry points |
| LLM providers | extension point | `AIAdapter` Protocol, `AdapterRegistry` |
| Workers, CronJobs, migration jobs | configuration | `components.<name>`, `jobs.<name>` in chart values |
| Extra network access | configuration | `networkPolicy.egressRules`, component `egress` tokens |
| A workload that needs a weaker security setting | named opt-out | per-component override in values |
| Kubernetes objects the library does not render | composition | your own templates next to `papita.all` |
| Extra CI jobs | composition | your caller `ci.yml`, wired into `CI gate` |
| App-specific agent guidance | configuration | `.cursor/rules/project/`, `.cursor/AGENTS.md` |

## Backend

All examples below run against the current release.

### Settings

Subclass `PlatformSettings`, give the app its own environment prefix, and guard every secret, so
a missing, short or placeholder value fails at startup instead of in production:

```python
from pydantic import SecretStr, field_validator
from pydantic_settings import SettingsConfigDict

from papita.core import PlatformSettings
from papita.core.settings import require_secret


class AppSettings(PlatformSettings):
    model_config = SettingsConfigDict(env_prefix="MYAPP_", extra="ignore")

    session_secret: SecretStr
    invoice_page_size: int = 50

    @field_validator("session_secret")
    @classmethod
    def _secret(cls, value: SecretStr) -> SecretStr:
        return require_secret(value, name="session_secret")
```

Keep the inherited validators. They enforce explicit `allowed_hosts` outside `local` and `ci`,
reject wildcard CORS origins and refuse `docs_enabled` in prod.

### Domain errors

Domain errors stay in the app's `domain/` package. There are two ways to turn them into the
standard error envelope:

- **Register** plain domain exceptions. Registering a base class covers its subclasses, and the
  client sees only the registered `message` unless `expose_message=True`:

  ```python
  from papita.core import ErrorRegistry


  class BillingError(Exception): ...
  class CardDeclined(BillingError): ...


  errors = ErrorRegistry()
  errors.register(BillingError, http_status=402, code="BILLING_FAILED")
  # pass error_registry=errors to create_app
  ```

- **Subclass** a standard `PlatformError` when the error belongs to the application layer:

  ```python
  from papita.core import ConflictError


  class SeatLimitReached(ConflictError):
      code = "SEAT_LIMIT_REACHED"


  raise SeatLimitReached("All seats are taken.", expose=True)  # 409, message shown to the client
  ```

Use `expose=True` only for messages written for users. Internal details stay out of the
response by default.

### Health checks and middleware

```python
from papita.web import HealthRegistry

health = HealthRegistry()
health.add("database", check_database)                   # raises on failure
health.add("search", check_search, critical=False)       # failure reports "degraded", stays ready
```

`create_app` installs the hardened middleware stack. To add app-specific middleware, call
`app.add_middleware(...)` after `create_app`. Starlette puts middleware added later on the
outside, so it runs before the framework's middleware: it must not depend on correlation IDs or
rely on the body-size limit. Do not re-implement or remove the framework's middleware; if one
of them gets in the way, configure it (for example `CsrfConfig(exempt_paths=...)`) or open an
issue.

### Plugins

Use `PluginRegistry` for anything the app loads by name: ingestors, parsers, notification
sinks. Each plugin is a callable with a `PLUGIN_MANIFEST` whose `name` matches its entry-point
name:

```python
from papita.plugins import PluginManifest


class EmailSource:
    PLUGIN_MANIFEST = PluginManifest(name="email", version="1.0.0", kind="source")
```

```toml
# pyproject.toml of the package that ships the plugin
[project.entry-points."myapp.sources"]
email = "myapp_email.source:EmailSource"
```

```python
from papita.plugins import PluginRegistry

sources = PluginRegistry[EmailSource]("myapp.sources", allowlist_env="MYAPP_SOURCES")
source = sources.get("email")
```

Plugin code counts as untrusted: a plugin that fails to import or has an invalid manifest is
recorded and skipped, and an allowlist decides which plugins may load.

### Other ports

- **Tenancy:** `TenancyConfig(mode=TenancyMode.SINGLE_OWNER, ...)` for personal or single-org
  apps; the RLS helpers and `assert_rls_coverage` work the same in both modes.
- **RBAC:** describe permissions in a `PermissionCatalog`, and implement `ScopeResolver` (and
  `GrantRepository`) over the app's own tables for hierarchical scopes.
- **Identity:** any standards-compliant OIDC provider is configuration:
  `OidcProviderConfig.from_discovery(..., expected_issuer=...)` plus `OidcIdTokenVerifier`.
- **Idempotency:** use `papita.data.idempotency.PostgresIdempotencyStore` when the effect is a
  database write (same transaction) and `papita.redis.idempotency.RedisIdempotencyStore` for
  external effects. A different backend implements the `IdempotencyStore` Protocol.
- **AI providers:** implement the `AIAdapter` Protocol (`name`, `model`, `async complete`) and
  register it in an `AdapterRegistry`. Outbound calls go through the SSRF guard.

### Money, document parsers and partial updates

`papita.core.money` holds the arithmetic; the document formats stay in the app. A parser for
one source reads its own layout, then hands numbers to the framework:

```python
from papita.core.money import PricedLine, explain_line_total, parse_decimal, parse_percent, reconcile_totals


def read_row(cells: RowCells) -> PricedLine:  # app code: knows this source's columns
    qty = parse_decimal(cells.qty, decimal_separator=",", group_separator=".")
    unit = parse_decimal(cells.unit, decimal_separator=",", group_separator=".")
    total = parse_decimal(cells.total, decimal_separator=",", group_separator=".")
    percents = [parse_percent(text, decimal_separator=",") for text in cells.percents]
    readings = explain_line_total(qty * unit, total, discount_candidates=percents, tax_candidates=percents)
    if not readings:
        raise RowNeedsReview(cells)  # app error, a PlatformError subclass
    best = readings[0]
    return PricedLine(qty, unit, best.discount_percent or 0, best.tax_percent or 0)
```

- Corrections go through `line.with_changes(...)` on the gross unit price. If a source stores
  only net prices, build lines with `PricedLine.from_net_unit_price`.
- Check document footers with `reconcile_totals(basis, payable, printed_tax=..., line_tax=...,
  adjustment=...)` and route a mismatch to review; the source-specific footer wording stays in
  the parser.
- PATCH schemas subclass `PatchModel` with every field optional; list fields that may change
  but never be emptied in `not_clearable`. Persist `patch.changes()`; `None` means clear.

### Wrapping a framework component

When a component almost fits, wrap it in an adapter in `infrastructure/` and expose the app's
own port to the application layer. The use cases depend on the port, not on the framework
class, so a later framework change touches one adapter:

```python
# application/ports.py
from typing import Protocol


class InvoiceEvents(Protocol):
    def invoice_paid(self, invoice_id: str) -> None: ...


# infrastructure/events.py
from papita.data.outbox import OutboxWriter


class OutboxInvoiceEvents:
    def __init__(self, writer: OutboxWriter) -> None:
        self._writer = writer

    def invoice_paid(self, invoice_id: str) -> None:
        self._writer.add("invoice.paid", {"invoice_id": invoice_id})
```

The architecture test (`assert_layer_imports`) keeps this boundary: `domain` and
`application` may not import the framework's adapters.

## Frontend

- **API client:** configure `createApiClient({ baseUrl, onUnauthorized, headers, timeoutMs })`
  once and share it. Do not write a second fetch wrapper.
- **Query keys and i18n:** build the app's keys with `createQueryKeys` and its catalogs with
  `createI18n`; the app owns the resources and messages.
- **UI:** compose `@papita/ui` primitives (`Button`, `Input`, `FormField`, `Dialog`,
  `StatusNotice`) into app components, and theme them through the design tokens. Keep app
  components in the app.
- **Tables and amounts:** build list and line-editing screens from `DataTable`,
  `NumberCellInput`, `CalculatedCell`, `TableColumnsMenu` and `TablePagination`, with column
  ids shared with `useTablePreferences`. Parse typed numbers with `parseDecimal` and an explicit
  `NumberFormat`, and compute previews with `computeLineAmounts`; app-specific filters or cell
  types are app components that compose these.
- **BFF:** pass the app's routes, public paths and CSP sources as options to
  `createAuthProxy`, `createBffProxy` and `buildCsp`. `assertCspSources` rejects unsafe sources.
- Domain logic stays in the backend. The frontend presents results and maps server errors
  (`mapServerErrors`) to form fields.

## Helm chart

### Components and jobs

Every workload is an entry in `components`, and one-off tasks are entries in `jobs`:

```yaml
components:
  exporter:
    kind: cronjob
    schedule: "30 2 * * *"
    timeZone: Etc/UTC
    image:
      name: <app>-api
      digest: sha256:<digest>
    args: [export]
    resources:
      requests: { cpu: 50m, memory: 128Mi }
      limits: { memory: 256Mi }
    envFromSecrets: [app-runtime]
    networkPolicy:
      egress: [dns, database, partner-api]

networkPolicy:
  egressRules:
    partner-api:
      cidrs: [192.0.2.0/24]
      ports: [443]
```

Every component gets a default-deny NetworkPolicy and opens only what its `ingressFrom` and
`egress` tokens name. An unknown token fails the render.

### Opt-outs

When a workload needs a weaker security setting, override it on **that component only**:

```yaml
components:
  legacy:
    securityContext: { readOnlyRootFilesystem: false }
```

Global weakening fails the render. Every opt-out is listed in the release NOTES, and in prod
it also fails the render unless `security.allowInsecure: true` is set. Treat that flag as a
reviewed exception with a comment explaining why, not as a default. The full list of what
counts as an opt-out is in the [chart README](../../charts/papita-app-lib/README.md#opt-outs-explicit-named-and-per-component).

### Objects the library does not render

Add your own templates next to `templates/all.yaml`, and reuse the library helpers so labels
and names stay consistent:

```yaml
# templates/podmonitor.yaml
apiVersion: monitoring.coreos.com/v1
kind: PodMonitor
metadata:
  name: {{ include "papita.fullname" . }}
  labels:
    {{- include "papita.labels" (dict "root" . "name" "api") | nindent 4 }}
spec:
  selector:
    matchLabels:
      {{- include "papita.selectorLabels" (dict "root" . "name" "api") | nindent 6 }}
  podMetricsEndpoints:
    - port: metrics
```

The label helpers take a dict with `root` and, for a component's labels, its `name`.

If you render components yourself instead of using `papita.all`, also include
`papita.validate` and `papita.networkpolicy.defaultDeny`
([Individual templates](../../charts/papita-app-lib/README.md#individual-templates)). An Argo
CD AppProject generated by `papita hub-snippets` allows only the kinds the library renders, so
a new kind also needs an AppProject change in the GitOps repository.

## CI

- Add app-specific jobs (end-to-end tests, migrations check, extra scanners) to your caller
  `ci.yml`, and add them to the `needs` of the `CI gate` job so the single required check still
  covers everything.
- Pass options through the reusable workflows' inputs (working directories, chart overlays,
  database image). Do not copy a reusable workflow into the app to change it: pin a newer
  framework SHA, or request an input.
- Keep the baseline: actions pinned by SHA, least-privilege `permissions`, no
  `pull_request_target`, no `secrets: inherit`. `papita doctor project` reports violations.

## Agent layer

- Put app-specific rules in `.cursor/rules/project/` and guidance in `.cursor/AGENTS.md`. Both
  are project-owned and never overwritten.
- Choose what the framework installs in `.papita/project.toml`: `harnesses`, `components`
  (`"auto"` or a list), `extra_components`, `exclude_components`, and read-only MCP tools in
  `[agents.mcp] allow_tools`.
- Install reviewed third-party packs with `papita agents install <pack>`; they stay pinned and
  hash-verified.

## Contributing an extension point upstream

When an app needs something the framework cannot express, propose it as a framework change:

1. Open an issue describing the need in generic terms: no app names, hosts or data.
2. Prefer a new extension point (a Protocol, a registry, a values key with a safe default) over
   app-specific behaviour.
3. Keep the security defaults. A new option that weakens them must be explicit, named and
   reported, like the chart opt-outs.
4. Ship tests and docs with the change, and an ADR when it is a design decision.
5. After the release, upgrade the app ([Update to a new framework release](updating.md)) and
   delete the app-side workaround.
