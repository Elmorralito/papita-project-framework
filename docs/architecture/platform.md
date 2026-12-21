# Runtime platform: containers, Helm, cluster integration

## Containers (template recipes)

> **Status: available in the Copier template.** Every generated app gets these recipes. The framework repository has no Dockerfile of its own; the example app's backend Dockerfile is generated ([`examples/minimal-app/`](../../examples/minimal-app/)). The framework's CI does not build these images.

- **Backend:**
  - Two-stage `python:3.14-slim`, pinned by digest.
  - Installs **from the lockfile** (`poetry export --without-hashes=false` piped to `pip install --require-hashes`).
  - pip, setuptools and wheel are removed from the runtime image.
  - Runs as UID 10001 with exec-form `ENTRYPOINT`.
  - `HEALTHCHECK` on `/health/live`.
  - `sitecustomize` TLS group fix, opt-out by environment variable.
- **Next.js:** three stages on `node:22-alpine` pinned by digest, standalone output, non-root, telemetry off.
- **Vite:** build on node, serve with `nginxinc/nginx-unprivileged` pinned by digest. It includes the SPA CSP, an SSE location and emptyDir-friendly temp paths (`/tmp`).
- **Build hygiene:** every build context has a `.dockerignore` with `**/.env*` and `!**/.env.example`.

## Compose on Proxmox VE

> **Status: partial.** Copier defaults to `deploy_target=compose-pve`. `papita compose check|render` and the guest reconcile script are in the repository. Reusable compose workflows and a release tag are still gated. See [ADR-0015](../adr/0015-compose-on-proxmox.md) and [deploy-compose-pve.md](../guides/deploy-compose-pve.md).

## Compose (local development)

> **Status: available in the Copier template** (`compose.yaml`, rendered into every generated app). The framework repository has no Compose file of its own.

- Ports are published on `127.0.0.1` only.
- Postgres uses SCRAM auth with a dev password from `.env`. It never uses `trust`.
- Redis has `requirepass` and `protected-mode yes`. Security state runs on its own instance with `maxmemory-policy noeviction`; an optional cache-only instance may use `allkeys-lru`.
- A one-shot `migrate` service; `api` and `web` start only after the health checks pass.

## Helm library chart `papita-app-lib`

Apps declare it as a dependency and describe their components in values. A minimal app chart has two templates, `templates/all.yaml` and `templates/NOTES.txt`:

```yaml
{{- include "papita.all" . }}
```

```yaml
{{ include "papita.notes" . }}
```

`papita.app` is an alias of `papita.all`; the example chart and the template use `papita.all`.

That renders every component's `Deployment`, `Service`, probes, PDB and HPA, plus the release-wide NetworkPolicies, ExternalSecrets, RBAC, Jobs and routes.

### Values contract

Abbreviated; the full reference is [`charts/papita-app-lib/README.md`](../../charts/papita-app-lib/README.md) and the working example is `charts/papita-app-example/`.

```yaml
app: { clientId: <client_id>, partOf: <app>, clientLabelKey: papita.io/client }  # → <clientLabelKey>: <client_id>
image: { registry: ghcr.io, owner: <owner>, pullPolicy: IfNotPresent }
hooks: { style: helm }                               # helm | argocd
imagePullSecrets: [{ name: ghcr-pull }]
security:                                            # hardened defaults; explicit opt-out only
  podSecurityContext: { runAsNonRoot: true, runAsUser: 10001, fsGroup: 10001, seccompProfile: { type: RuntimeDefault } }
  containerSecurityContext: { allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: { drop: [ALL] } }
  automountServiceAccountToken: false
  tmpEmptyDir: true
components:
  api:
    image: { name: <app>-backend, digest: "sha256:<64-hex>" }   # digest preferred; never latest
    args: [api]
    port: 8000
    probes: { startup: /health/live, readiness: /health/ready, liveness: /health/live }
    metrics: { enabled: true, port: 9100, path: /metrics }
    resources: { requests: { cpu: 50m, memory: 128Mi }, limits: { memory: 512Mi } }
    replicas: 1
    hpa: { enabled: false }
    pdb: { enabled: auto }                           # only when replicas > 1
    env: {}
    envFromSecrets: [app-runtime]
    networkPolicy: { ingressFrom: [web, ingress], egress: [dns, database, redis] }
  web: { ... }
  worker: { ... }                                    # no Service when port is unset
jobs:
  migrate: { component: api, args: [migrate], hook: pre }   # Helm pre-install/upgrade or Argo CD PreSync
  smoke: { component: api, args: [smoke], hook: post }      # any job with hook: post (Argo CD PostSync)
ingress: { enabled: false, className: nginx, host: <app>.<LAB_DOMAIN>, tls: [], allowedSourceRanges: [192.0.2.0/24] }  # nginx only; empty is an opt-out
publicRoute:                                         # Gateway API, public edge
  enabled: false
  gateway: { name: public, namespace: envoy-gateway-system }
  hostnames: [<app>.<PUBLIC_DOMAIN>]
  originVerify: { required: true, headerName: X-Origin-Verify, existingSecret: "" }   # see the library README for Argo CD
externalSecrets:
  enabled: true
  store: { name: <secret-store>, kind: ClusterSecretStore }
  refreshInterval: 1h
  secrets: { app-runtime: { remoteKey: /<org>/<cluster>/<app>/<env>/runtime, asHook: true } }   # Secret <fullname>-app-runtime; or existingSecret: <name>
networkPolicy: { enabled: true, dnsNamespace: kube-system, httpsEgress: { enabled: false, exceptCidrs: [RFC1918, CGNAT, link-local] }, orchestrator: { enabled: false, namespace: orchestrator, port: 7070 } }
datastores: { postgres: { inCluster: false, externalCidr: "" }, redis: { inCluster: false, externalCidr: "" } }
metricsScrape: { enabled: true, scraperServiceAccount: { name: <scraper-sa>, namespace: <ns> } }  # Role: services/proxy get
access: { rbac: { enabled: false, operators: [], viewers: [], allowSecrets: false, allowExec: false, allowJobCreate: false, allowDeploymentPatch: false } }
```

### Chart rules

- The library renders with **hardened defaults**. Weakening one globally (for example `security.containerSecurityContext.readOnlyRootFilesystem: false`) fails the render. Opt-outs are per component (for example `components.<name>.securityContext.readOnlyRootFilesystem: false`), are listed in `NOTES.txt`, and fail production renders unless `security.allowInsecure: true`. The full opt-out list (including token volumes, world-wide CIDRs and allow-all NetworkPolicy rules) is in the library README.
- `environment` must be `local`, `dev`, `ci`, `test`, `staging`, `preprod`, `prod` or `production`; `prod` and `production` turn on the production gate, and any other value fails the render.
- Every component image needs `image.digest` (preferred) or an explicit immutable tag, in every environment; an empty tag or `latest` fails the render. `values.<env>.image.yaml` holds the GitOps pins.
- Ingress for `/metrics` is never rendered. The metrics port is only reachable through the API service proxy.
- `charts/papita-app-example/values.schema.json` is a strict schema (unknown keys, `latest` and malformed digests are rejected) that app charts can copy. The Copier template ships a copy, and the template drift job fails when the two are not byte-identical.
- Every scalar the library writes into a manifest is quoted, and names, label keys and values, enums and quantities must match their Kubernetes format, so a value cannot inject YAML even when an app chart has no schema.
- **Tests:** `charts/papita-app-lib/tests/render-check.sh` runs `helm lint --strict` and `helm template` for every overlay of the example chart, plus negative and positive cases. kubeconform in strict mode runs in CI through `reusable-helm-check`. **Planned:** checkov with no baseline in CI (the library itself must pass cleanly).

## Cluster contract

The framework targets Kubernetes clusters on any infrastructure (Proxmox VE guests are one
supported target), delivered by Argo CD or plain Helm. Everything an app relies on is a chart
value with a default, so a different cluster only needs a different values overlay, never a
template fork.

| Concern | Values key | Default |
|---|---|---|
| Private ingress | `ingress.className` | `nginx` (ingress-nginx today; a Gateway API private edge is planned) |
| Public edge | `publicRoute.gateway.{name,namespace}` | Gateway API `public` in `envoy-gateway-system` |
| Public route opt-in | namespace label + `publicRoute.originVerify` | label `papita.io/public-routes: "true"`; every rule matches an origin-verify header whose value comes from a Secret, and the route is withheld when it cannot be read. `originVerify.required: false` (header enforced at the Gateway instead) drops the match and is an opt-out that production must allow with `security.allowInsecure` |
| Secrets | `externalSecrets.store`, `externalSecrets.secrets.*.remoteKey` | `ClusterSecretStore` named in values; paths `/<org>/<cluster>/<app>/<env>/<purpose>` |
| Image pull | `imagePullSecrets` | `ghcr-pull` |
| Storage | `persistence.storageClass` | none (must be set; clusters often have no default class) |
| Jobs orchestrator | `networkPolicy.orchestrator` | disabled; set namespace and port when a shared orchestrator (for example Hatchet) is used |
| Metrics | `metricsScrape.scraperServiceAccount` | Prometheus outside the cluster scrapes through the API service proxy `/api/v1/namespaces/<ns>/services/<svc>:<port>/proxy/metrics`, so the chart grants `services/proxy get` |
| Labels | `app.clientLabelKey` | `app.kubernetes.io/*` plus `papita.io/client: <client_id>` |
| NetworkPolicy | `networkPolicy.enabled` | on; some CNIs (for example plain flannel) do not enforce it, so verification includes an isolation probe and reports when policies are not enforced |

### Artifacts the app repo owns

- `.papita/helm.yaml` (`HelmDeployRequest`): the template generates it with placeholders; `client_id`, `namespace` and `release` must match the app registry in your GitOps repository, and `chart.path` must be under `deploy/`.
- `.papita/iac.yaml` (`WorkloadRequest`): optional, used to request PVE guests.
- `deploy/chart/values.<env>.image.yaml`: GitOps image pins, never `latest`.
- Observability: JSON logs to stdout, `/metrics` through the API proxy, alert rules in `deploy/observability/rules/*.yml` (labels `severity` and `plane`), and a Grafana dashboard JSON whose datasource UID is a template variable.

### Onboarding in your GitOps repository (outside the framework)

1. Add one Argo CD AppProject per environment (`<app>-<env>`), or reuse an existing one.
2. Add an Argo CD `Application` per environment.
3. Create the namespace, ServiceAccount and Role.
4. Add the DNS entry for `<app>.<LAB_DOMAIN>`.
5. Register the app in the GitOps repository's app registry, if it keeps one.
6. Create the parameters in a secret store supported by External Secrets (values never in git).
7. Add the Prometheus proxy scrape job and an uptime monitor on the app's health endpoint.
8. Issue the CI token of each AppProject's `ci-sync` role and store it as the `ARGOCD_AUTH_TOKEN` secret of the matching GitHub Environment.

`papita hub-snippets` prints steps 1, 2 and 6 with placeholders for a human to review and apply in the GitOps repository. It never applies anything. The output follows these rules:

- **Env branches.** Each Application tracks the env branch `release/<env>` in the app repository (prefix configurable with `--env-branch-prefix`), never `main`. Promotion moves that branch to a commit built on top of the release tag whose only change is the image pin in `values.<env>.image.yaml`; `papita gitops pin` writes the pin and `papita gitops check-commit` verifies a commit is pin-only.
- **Least-privilege AppProject per environment.** One source repository, one destination namespace (`<namespace>-<env>`), no cluster-scoped kinds, and a namespaced whitelist of exactly the kinds the library chart renders, so an app chart cannot create anything else. Orphaned resources raise a warning. `--project` skips the generated AppProjects and uses an existing one for both environments.
- **Preprod syncs automatically** with prune and self-heal, and keeps the resources finalizer so deleting the Application cleans up.
- **Prod syncs manually.** No automated sync: every prod release is an explicit sync triggered by an approved promotion. No resources finalizer: deleting the Application must never cascade-delete prod. A commented sync-window example shows how to restrict when prod may sync.
- **CI token scoped to get and sync.** Each AppProject defines a `ci-sync` role that may only `get` and `sync` its own Application. The token issued for that role lives in the GitHub Environment of that environment, so a leaked preprod token cannot touch prod, and no token can change project, repository or cluster settings.
- Both environments use `CreateNamespace=false`, `PruneLast=true` and a bounded retry. Every interpolated value is validated, so the output cannot carry injected YAML.

## Guarded local deploy

> **Status: available in the Copier template** (`deploy/scripts/papita-deploy.sh`, rendered into every generated app).

`deploy/scripts/papita-deploy.sh` deploys to a non-production environment from a developer machine. It:

- refuses to run in CI;
- treats the namespace and release as `readonly` constants;
- calls `assert_not_prod` and runs a `can-i` preflight;
- requires interactive confirmation;
- creates secrets from files under `umask 077`;
- runs `helm upgrade --install --atomic --wait`;
- runs isolation probes.
