# Runtime platform: containers, Helm, cluster integration

## Containers (template recipes)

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

## Compose (local development)

- Ports are published on `127.0.0.1` only.
- Postgres uses SCRAM auth with a dev password from `.env`. It never uses `trust`.
- Redis has `requirepass`, `protected-mode yes` and `maxmemory-policy volatile-lru`. Security state goes in its own logical database.
- A one-shot `migrate` service; `api` and `web` start only after the health checks pass.

## Helm library chart `papita-app-lib`

Apps declare it as a dependency and describe their components in values. A minimal app template is just:

```yaml
{{- include "papita.app" . }}
```

That renders every component's `Deployment`, `Service`, probes, PDB and HPA, plus the release-wide NetworkPolicies, ExternalSecrets, RBAC, Jobs and routes.

### Values contract

Abbreviated; the full reference is [`charts/papita-app-lib/README.md`](../../charts/papita-app-lib/README.md) and the working example is `charts/papita-app-example/`.

```yaml
app: { clientId: <client_id>, partOf: <app>, clientLabelKey: papita.io/client }  # → <clientLabelKey>: <client_id>
image: { registry: ghcr.io, owner: <owner>, pullPolicy: IfNotPresent }
hooks: { style: helm }                               # helm | argo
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
  migrate: { component: api, args: [migrate], hook: pre }   # Helm pre-install/upgrade or Argo PreSync
  smoke: { component: api, args: [smoke], hook: post }      # any job with hook: post (Argo PostSync)
ingress: { enabled: false, className: nginx, host: <app>.<LAB_DOMAIN>, tls: [], allowedSourceRanges: [] }
publicRoute:                                         # Gateway API, public edge
  enabled: false
  gateway: { name: public, namespace: envoy-gateway-system }
  hostnames: [<app>.<PUBLIC_DOMAIN>]
  originVerify: { headerName: X-Origin-Verify, existingSecret: "" }   # value injected at apply time, never in git
externalSecrets:
  enabled: true
  store: { name: <secret-store>, kind: ClusterSecretStore }
  refreshInterval: 1h
  secrets: { app-runtime: { remoteKey: /<org>/<cluster>/<app>/<env>/runtime } }   # or existingSecret: <name>
networkPolicy: { enabled: true, dnsNamespace: kube-system, httpsEgress: { enabled: false, exceptCidrs: [RFC1918, CGNAT, link-local] }, orchestrator: { enabled: false, namespace: orchestrator, port: 7070 } }
datastores: { postgres: { inCluster: false, externalCidr: "" }, redis: { inCluster: false, auth: true } }
metricsScrape: { enabled: true, scraperServiceAccount: { name: <scraper-sa>, namespace: <ns> } }  # Role: services/proxy get
access: { rbac: { enabled: false, operators: [], viewers: [], allowSecrets: false } }
```

### Chart rules

- The library renders with **hardened defaults**. Turning anything off requires an explicit value, such as `security.containerSecurityContext.readOnlyRootFilesystem: false`, which the chart logs in `NOTES.txt`.
- Every component image needs `image.digest` (preferred) or an explicit immutable tag, in every environment; an empty tag or `latest` fails the render. `values.<env>.image.yaml` holds the GitOps pins.
- Ingress for `/metrics` is never rendered. The metrics port is only reachable through the API service proxy.
- `values.schema.json` is shipped for the app chart template.
- **Tests:** `helm lint`, `helm template` against fixture values for each profile, kubeconform with strict mode, and checkov with no baseline (the library itself must pass cleanly).

## Cluster contract

The framework targets Kubernetes clusters running on Proxmox VE guests and delivered by
Argo CD. Everything an app relies on is a chart value with a default, so a different
cluster only needs a different values overlay, never a template fork.

| Concern | Values key | Default |
|---|---|---|
| Private ingress | `ingress.className` | `nginx` |
| Public edge | `publicRoute.gateway.{name,namespace}` | Gateway API `public` in `envoy-gateway-system` |
| Public route opt-in | namespace label + `publicRoute.originVerify` | label `papita.io/public-routes: "true"`; every rule matches an origin-verify header whose value comes from a Secret |
| Secrets | `externalSecrets.store`, `externalSecrets.secrets.*.remoteKey` | `ClusterSecretStore` named in values; paths `/<org>/<cluster>/<app>/<env>/<purpose>` |
| Image pull | `imagePullSecrets` | `ghcr-pull` |
| Storage | `persistence.storageClass` | none (must be set; clusters often have no default class) |
| Jobs orchestrator | `networkPolicy.orchestrator` | disabled; set namespace and port when a shared orchestrator (for example Hatchet) is used |
| Metrics | `metricsScrape.scraperServiceAccount` | Prometheus outside the cluster scrapes through the API service proxy `/api/v1/namespaces/<ns>/services/<svc>:<port>/proxy/metrics`, so the chart grants `services/proxy get` |
| Labels | `app.clientLabelKey` | `app.kubernetes.io/*` plus `papita.io/client: <client_id>` |
| NetworkPolicy | `networkPolicy.enabled` | on; some CNIs (for example plain flannel) do not enforce it, so verification includes an isolation probe and reports when policies are not enforced |

### Artifacts the app repo owns

- `.papita/helm.yaml` (`HelmDeployRequest`): the template generates it with placeholders; `client_id`, `namespace` and `release` must match the GitOps hub's registry, and `chart.path` must be under `deploy/`.
- `.papita/iac.yaml` (`WorkloadRequest`): optional, used to request PVE guests.
- `deploy/chart/values.<env>.image.yaml`: GitOps image pins, never `latest`.
- Observability: JSON logs to stdout, `/metrics` through the API proxy, alert rules in `deploy/observability/rules/*.yml` (labels `severity` and `plane`), and a Grafana dashboard JSON whose datasource UID is a template variable.

### Onboarding in the GitOps hub (outside the framework)

1. Add the repo and namespaces to the Argo CD AppProject.
2. Add an Argo CD `Application` per environment.
3. Create the namespace, ServiceAccount and Role.
4. Add the DNS entry for `<app>.<LAB_DOMAIN>`.
5. Register the app in the hub's Helm client registry.
6. Create the secret-store parameters (values never in git).
7. Add the Prometheus proxy scrape job and an uptime monitor on the app's health endpoint.

`papita hub-snippets` prints these changes with placeholders for a human to review and apply in the hub repo. It never applies anything.

## Guarded local deploy

`deploy/scripts/papita-deploy.sh` deploys to a non-production environment from a developer machine. It:

- refuses to run in CI;
- treats the namespace and release as `readonly` constants;
- calls `assert_not_prod` and runs a `can-i` preflight;
- requires interactive confirmation;
- creates secrets from files under `umask 077`;
- runs `helm upgrade --install --atomic --wait`;
- runs isolation probes.
