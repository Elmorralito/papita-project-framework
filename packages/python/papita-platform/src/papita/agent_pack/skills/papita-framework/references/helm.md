# `papita-app-lib` chart

Add the library to the app chart's `Chart.yaml`, pinned to the framework tag (`vX.Y.Z` →
`X.Y.Z`), then run `helm dependency build`:

```yaml
dependencies:
  - name: papita-app-lib
    version: X.Y.Z
    repository: oci://ghcr.io/elmorralito/charts   # file://../papita-app-lib inside the framework repo
```

A Helm library chart (`type: library`) that renders application workloads hardened by
default. You describe workloads as component dictionaries under `components` and `jobs`; the
library renders Deployments, CronJobs, hook Jobs, Services, ServiceAccounts, ConfigMaps, PVCs,
HPAs, PDBs, NetworkPolicies, External Secrets Operator v1 `ExternalSecret`s, a private Ingress,
a public Gateway API `HTTPRoute` and scrape/access RBAC. Unsafe values fail the render instead
of producing a weaker manifest. A complete consumer is `charts/papita-app-example`.

## Use it for

- App charts with an API, a web frontend, workers and scheduled jobs.
- Migration Jobs as pre-sync hooks and smoke tests as post-sync hooks.
- Secrets from secret-store paths, NetworkPolicy allowlists, private and public routing.

## Quick start

`templates/all.yaml` and `templates/NOTES.txt`:

```yaml
{{- include "papita.all" . }}
```

```yaml
{{ include "papita.notes" . }}
```

`values.yaml` (cluster specifics go in `values.<env>.yaml` overlays):

```yaml
environment: dev
app: { clientId: tenant-a, partOf: example }
image: { registry: ghcr.io, owner: "<owner>" }
components:
  api:
    image: { name: example-api, digest: "sha256:<64 hex>" }
    args: [api]
    port: 8000
    metrics: { enabled: true, port: 9100 }
    resources: { requests: { cpu: 50m, memory: 128Mi }, limits: { memory: 512Mi } }
    config: { LOG_LEVEL: info }
    envFromSecrets: [app-runtime]
    networkPolicy: { ingressFrom: [web, ingress], egress: [dns, database] }
  web:
    image: { name: example-web, digest: "sha256:<64 hex>" }
    port: 8080
    resources: { requests: { cpu: 25m, memory: 64Mi }, limits: { memory: 256Mi } }
    networkPolicy: { ingressFrom: [ingress], egress: [dns, api] }
jobs:
  migrate: { component: api, args: [migrate], hook: pre }
externalSecrets:
  store: { name: "<secret-store>", kind: ClusterSecretStore }
  secrets:
    app-runtime: { remoteKey: /<org>/<cluster>/example/dev/runtime }
datastores:
  postgres: { externalCidr: 192.0.2.10/32 }
ingress:
  enabled: true
  host: app.example.internal
  paths: [{ path: /api, component: api }, { path: /, component: web }]
```

## Key APIs

| Named template | Renders |
|---|---|
| `papita.all` (alias `papita.app`) | Validation, default deny, ExternalSecrets, every component and job, Ingress, HTTPRoute, metrics and access RBAC |
| `papita.validate` | Nothing; fails on global weakening, bad names or kinds, production opt-outs |
| `papita.component` | One component: ServiceAccount, ConfigMap, PVC, Deployment/CronJob, Service, HPA, PDB, NetworkPolicy |
| `papita.deployment`, `papita.cronjob`, `papita.job` | Single workloads; `papita.job` takes `(dict "root" . "name" "migrate")` |
| `papita.service`, `papita.serviceaccount`, `papita.configmap`, `papita.pvc`, `papita.hpa`, `papita.pdb` | Single objects (`(dict "root" . "name" "api" "component" …)`) |
| `papita.networkpolicy`, `papita.networkpolicy.defaultDeny` | Per-workload allow policy; release-wide default deny |
| `papita.externalsecret`, `papita.externalsecrets` | One / every entry of `externalSecrets.secrets` |
| `papita.ingress`, `papita.httproute` | Private Ingress; public HTTPRoute with the origin-verify header match |
| `papita.metricsRbac`, `papita.accessRbac`, `papita.notes` | `services/proxy get` for the scraper; operator/viewer Roles; NOTES text |
| `papita.fullname`, `papita.componentFullname`, `papita.labels`, `papita.selectorLabels`, `papita.image`, `papita.secretName` | Helpers |

| Values key | Contract |
|---|---|
| `environment` | `prod` / `production` turns on the production gate |
| `components.<name>.image.{name,repository,registry,owner,tag,digest}` | `digest` (`sha256:<64 hex>`) preferred; tag `latest`, or neither digest nor tag, fails |
| `components.<name>.resources` | `requests.cpu`, `requests.memory` and `limits.memory` required |
| `components.<name>.{kind,port,replicas,probes,metrics,hpa,pdb,persistence,schedule}` | `kind`: `deployment` \| `cronjob`; `port: 0` means no Service, probes or routes; `pdb.enabled: auto` |
| `components.<name>.{config,env,envFromSecrets,envFromConfigMaps}` | Non-secret config as ConfigMap; secrets by `externalSecrets.secrets` name |
| `components.<name>.networkPolicy.{ingressFrom,egress}` | Tokens: `release`, `ingress`, `gateway`, `dns`, `database`, `redis`, `https`, `orchestrator`, component names, `networkPolicy.egressRules` names |
| `components.<name>.{securityContext,podSecurityContext,automountServiceAccountToken}` | The only place opt-outs are allowed |
| `jobs.<name>.{component,args,hook,hookWeight}` | `hook`: `pre` \| `post` \| `none`; inherits the component's image, env, secrets, resources |
| `externalSecrets.{store.name,store.kind,refreshInterval,asHook,secrets.<name>.{remoteKey,data,existingSecret,targetName}}` | `store.name` has no default and is required |
| `networkPolicy.{enabled,apiServerCidrs,httpsEgress,orchestrator,egressRules}`, `datastores.{postgres,redis}` | Egress targets and CIDRs |
| `ingress.{enabled,className,host,paths,allowedSourceRanges,tls}` | `/metrics` paths fail the render |
| `publicRoute.{enabled,gateway,hostnames,paths,originVerify.{required,headerName,existingSecret,key,value}}` | Fails without origin verify; unreadable Secret skips the route (fail closed) |
| `security.allowInsecure`, `hooks.style`, `metricsScrape.scraperServiceAccount`, `access.rbac` | Production escape hatch, `helm` \| `argocd` hooks, scraper identity, namespaced RBAC |

## Invariants

- Render the release with `papita.all`; never fork library templates or hand-write workloads
  next to it. If you compose templates yourself, include `papita.validate` and
  `papita.networkpolicy.defaultDeny`.
- Hardening defaults stay on (non-root UID 10001, read-only root filesystem, `drop: [ALL]`,
  seccomp `RuntimeDefault`, no ServiceAccount token, size-limited `/tmp`, probes, default-deny
  NetworkPolicy). Opt-outs are per component and announced in NOTES; production fails unless
  `security.allowInsecure: true`, which needs human approval.
- Images are pinned by `image.digest`; never `latest` or an empty tag. Every component sets
  `requests.cpu`, `requests.memory` and `limits.memory`.
- Secrets only via `externalSecrets.secrets.<name>` paths from the named store; values files
  hold remote key paths, never values. Never commit `publicRoute.originVerify.value`.
- `/metrics` is never routable; scrape through the API service proxy (`metricsScrape`).
- Cluster specifics (ingress class, Gateway, storage class, store name, CIDRs) live in values
  overlays. Never run `helm install|upgrade` yourself; use the `guarded-deploy` skill.

## Extension points

- Per component: `extraEmptyDirs`, `extraVolumes`, `extraVolumeMounts`, `lifecycle`,
  `topologySpread`, `podAnnotations`, `podLabels`, `networkPolicy.extraIngress|extraEgress`.
- Release: `networkPolicy.egressRules.<rule>`, `hooks.style: argocd`, per-secret `store` and
  `template`, `access.rbac`, `persistence.storageClass`.

## Verify

```bash
helm dependency build charts/<app>
helm lint charts/<app> -f charts/<app>/values.yaml -f charts/<app>/values.prod.yaml
helm template <app> charts/<app> -f charts/<app>/values.yaml -f charts/<app>/values.prod.yaml >/tmp/<app>.yaml
# framework repo (offline; needs helm and mikefarah yq v4):
charts/papita-app-lib/tests/render-check.sh
```

Run kubeconform and checkov on the rendered output before opening a PR.

## Common mistakes

- Setting `security.containerSecurityContext.readOnlyRootFilesystem: false` (or another global
  weakening) instead of a named per-component override; the render fails.
- Enabling `persistence` without a StorageClass, or a CronJob without `schedule`.
- Naming a component after a reserved token (`release`, `ingress`, `dns`, `database`, ...).
- Expecting an `existingSecret` origin-verify value to resolve in offline renders or Argo CD;
  the HTTPRoute is skipped (see NOTES).
- Assuming NetworkPolicy isolates traffic on a CNI that does not enforce it; verify with a probe.
