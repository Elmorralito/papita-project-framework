# papita-app-lib

A Helm **library** chart (`type: library`) that renders application workloads that are hardened by default ([ADR-0009](../../docs/adr/0009-helm-library-chart.md)). You describe the workloads as component dictionaries in values. The library renders Deployments, CronJobs, migration Jobs, Services, ServiceAccounts, HPAs, PDBs, NetworkPolicies, ExternalSecrets, an Ingress, a Gateway API HTTPRoute and the metrics RBAC.

The cluster-facing defaults follow the *Cluster contract* in [`docs/architecture/platform.md`](../../docs/architecture/platform.md). To target a different cluster, change the values overlay, never the templates.

## Usage

> **Status: OCI publishing is planned, not yet available.** The release workflow does not push the chart to `oci://ghcr.io/elmorralito/charts` yet. Until it does, copy `charts/papita-app-lib` from a checkout of the framework at a release tag into your chart's `vendor/papita-app-lib/`, commit it, and depend on it with a `file://` path. Keep your chart's `charts/` directory gitignored. Vendoring only a packaged `.tgz` without a `repository` does not work with `helm dependency build`, which the reusable Helm check runs: Helm then looks for an unpacked `charts/papita-app-lib/` directory and fails.

`Chart.yaml` of the app chart (interim, with the library from tag `vX.Y.Z` vendored under `vendor/papita-app-lib/`):

```yaml
apiVersion: v2
name: my-app
type: application
version: 0.1.0
appVersion: "0.1.0"
dependencies:
  - name: papita-app-lib
    version: X.Y.Z
    repository: file://vendor/papita-app-lib
    # planned: repository: oci://ghcr.io/elmorralito/charts
```

Then run `helm dependency update` and commit your chart's `Chart.lock`. Step-by-step setup and upgrades: [Start a new project](../../docs/guides/new-project.md#5-helm-chart) and [Update to a new framework release](../../docs/guides/updating.md).

Inside this repository the example chart uses `file://../papita-app-lib` with the range `>=0.1.0-0`, so it keeps resolving across lockstep version bumps. Its `Chart.lock` is not committed (it is gitignored, together with the vendored `charts/`), because a lock of an in-repo library goes stale on every bump. Without a lock, `helm dependency build` resolves the range and writes a fresh one.

`templates/all.yaml` renders the whole release:

```yaml
{{- include "papita.all" . }}
```

`templates/NOTES.txt` announces opt-outs and routing caveats:

```yaml
{{ include "papita.notes" . }}
```

See [`charts/papita-app-example`](../papita-app-example) for a complete app with `api`, `web`, `worker`, a nightly CronJob and a `migrate` Job, plus `values.preprod.yaml` and `values.prod.yaml` overlays.

### Individual templates

Every per-component template takes a dict with `root`, `name`, and optionally the raw `component` (or `job`) values. Library defaults are always merged underneath.

```yaml
{{- include "papita.validate" . }}
{{- include "papita.networkpolicy.defaultDeny" . }}
{{- include "papita.deployment" (dict "root" . "name" "api" "component" .Values.components.api) }}
{{- include "papita.service" (dict "root" . "name" "api" "component" .Values.components.api) }}
{{- include "papita.networkpolicy" (dict "root" . "name" "api" "component" .Values.components.api) }}
{{- include "papita.job" (dict "root" . "name" "migrate") }}
```

If you compose templates yourself, include `papita.validate` and `papita.networkpolicy.defaultDeny` too. `papita.all` does both for you.

| Template | Argument | Renders |
|---|---|---|
| `papita.all` / `papita.app` | root | everything below, after `papita.validate` |
| `papita.validate` | root | nothing; fails on unsafe values |
| `papita.component` | component dict | ServiceAccount, ConfigMap, PVC, Deployment/CronJob, Service, HPA, PDB, NetworkPolicy |
| `papita.deployment` | component dict | Deployment (`kind: deployment`) |
| `papita.cronjob` | component dict | CronJob (`kind: cronjob`, requires `schedule`) |
| `papita.job` | `(dict "root" . "name" "migrate" ["job" …])` | Job from `jobs.<name>`, as a Helm or Argo CD hook |
| `papita.service` | component dict | Service (`http` and a separate `metrics` port) |
| `papita.serviceaccount` | component dict | ServiceAccount with `automountServiceAccountToken: false` |
| `papita.configmap` | component dict | ConfigMap from `config` (loaded with `envFrom`) |
| `papita.pvc` | component dict | PVC when `persistence.enabled` |
| `papita.hpa` | component dict | `autoscaling/v2` HPA |
| `papita.pdb` | component dict | PodDisruptionBudget |
| `papita.networkpolicy` | component or job dict | Per-workload NetworkPolicy |
| `papita.networkpolicy.defaultDeny` | root | Release-wide default deny (ingress and egress) |
| `papita.externalsecret` | `(dict "root" . "name" "app-runtime" "secret" …)` | One ESO v1 ExternalSecret |
| `papita.externalsecrets` | root | Every entry in `externalSecrets.secrets` |
| `papita.ingress` | root | Private Ingress (`className: nginx`) |
| `papita.httproute` | root | Public HTTPRoute with the origin-verify header match |
| `papita.metricsRbac` | root | Role and RoleBinding granting `services/proxy get` to the scraper |
| `papita.accessRbac` | root | Operator and viewer Roles and RoleBindings (`access.rbac`) |
| `papita.notes` | root | NOTES text |
| Helpers | | `papita.fullname`, `papita.componentFullname` (63-char safe), `papita.labels`, `papita.selectorLabels`, `papita.podLabels`, `papita.image`, `papita.podAnnotations`, `papita.secretName` (`(dict "root" . "v" $values "name" "app-runtime")`), `papita.values`, `papita.effective` |

## Hardening defaults

Every pod the library renders gets the same hardened spec, whether it belongs to a Deployment, a Job or a CronJob:

| Setting | Default |
|---|---|
| Pod `securityContext` | `runAsNonRoot: true`, `runAsUser: 10001`, `runAsGroup: 10001`, `fsGroup: 10001`, `seccompProfile.type: RuntimeDefault` |
| Container `securityContext` | `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true`, `privileged: false`, `capabilities.drop: [ALL]` |
| `/tmp` | Always mounted as an `emptyDir` with `sizeLimit` (`security.tmpSizeLimit`, default `64Mi`). It cannot be disabled. Add more writable paths with `extraEmptyDirs` |
| ServiceAccount token | Not mounted (`automountServiceAccountToken: false` on the pod and on the ServiceAccount). Mounting one, with `automountServiceAccountToken: true` or with a `projected` extra volume that has a `serviceAccountToken` source, is an opt-out |
| `enableServiceLinks` | `false` |
| `terminationGracePeriodSeconds` | `30` |
| Probes | startup and liveness `GET /health/live`, readiness `GET /health/ready` on the `http` port. Components without a port get no probes |
| Resources | **Required.** The render fails unless `requests.cpu`, `requests.memory` and `limits.memory` are all set |
| Images | **Pinned.** The render fails on an empty tag with no digest, on the tag `latest`, or on a malformed digest. `image.digest` is preferred |
| NetworkPolicy | On. A release-wide default deny covers ingress and egress, and each component and job gets its own allow policy |
| Volumes | `extraVolumes` may only use `emptyDir`, `configMap`, `secret`, `projected`, `downwardAPI`, `csi`, `ephemeral` or `persistentVolumeClaim`, and their names must be DNS labels. `hostPath`, NFS and every other node or network volume fail the render in **every** environment, even with `security.allowInsecure` |
| Services | `ClusterIP`. Any other `service.type` is an opt-out |
| Pod labels | `podLabels` cannot set `app.kubernetes.io/*`, `helm.sh/*` or the client label key, which carry the selector and ownership |
| PDB | `pdb.enabled: auto` renders a PDB only when `replicas` (or `hpa.minReplicas`) is greater than 1. `minAvailable`/`maxUnavailable` are an integer or a percentage (`"50%"`). A PDB that could never allow an eviction (`maxUnavailable: 0` or `0%`, or a `minAvailable` that reaches the replica count; percentages round up, so any percentage above `0%` blocks a single replica) fails the render |
| Value formats | Every scalar written into a manifest is quoted (or rendered through `toYaml`), so a newline can never add a key or a document. On top of that, names (`nameOverride`, `fullnameOverride`, `serviceAccount.name`, `priorityClassName`, `ingress.className`, StorageClasses, the scraper ServiceAccount), the `app.*` label key and values, `image.pullPolicy`, `service.type`, `concurrencyPolicy` and `persistence.size` must match their Kubernetes format, also when the app chart has no values schema |
| HPA | `hpa.minReplicas` must be ≥ 1 and `hpa.maxReplicas` ≥ `hpa.minReplicas` |
| Rollout | `RollingUpdate` with `maxUnavailable: 0` and `maxSurge: 1`. Components with persistence use `Recreate` |
| Checksums | `checksum/config` (from `config` and `env`) and `checksum/secrets` (from the `externalSecrets` definitions behind `envFromSecrets`) roll the pods when either changes |
| Persistence | `persistence.storageClass` has **no default**. Enabling persistence without a StorageClass fails |
| Ingress | `/metrics` is never routable, and a component whose metrics share the app port cannot be exposed |

### Opt-outs: explicit, named and per component

Global weakening of the defaults fails the render. For example, `security.containerSecurityContext.readOnlyRootFilesystem: false`, `security.podSecurityContext.runAsNonRoot: false`, `security.automountServiceAccountToken: true` and `security.tmpEmptyDir: false` are all rejected. To opt out, override the setting on the one component that needs it:

```yaml
components:
  legacy:
    securityContext: { readOnlyRootFilesystem: false }   # container-level override
    podSecurityContext: { runAsUser: 1000 }              # pod-level override
    automountServiceAccountToken: true                   # only if it really talks to the API server
```

These all count as opt-outs:

- weakening any hardened default above (pod or container `securityContext`, `automountServiceAccountToken`), including `privileged: true`, `capabilities.add`, and UID or GID `0` (`runAsUser: 0` or `runAsGroup: 0`, pod or container);
- a `projected` extra volume with a `serviceAccountToken` source (it mounts an API token, like `automountServiceAccountToken: true`);
- `windowsOptions.hostProcess: true` (pod or container);
- `appArmorProfile.type` other than `RuntimeDefault` or `Localhost` (pod or container), or a legacy `container.apparmor.security.beta.kubernetes.io/*` pod annotation other than `runtime/default` or `localhost/*`;
- `seLinuxOptions.type` other than `container_t`, `container_init_t`, `container_kvm_t` or `container_engine_t` (the Pod Security baseline allowlist; for example `spc_t` or the unconfined `container_runtime_t`), and any `seLinuxOptions.user` or `seLinuxOptions.role` (pod or container; `level` is allowed);
- any pod `sysctls`;
- `procMount` other than `Default`;
- a probe or `lifecycle` handler with `httpGet.host` or `tcpSocket.host` (the kubelet would connect to that host instead of the pod);
- `service.type` other than `ClusterIP`;
- `networkPolicy.enabled: false`;
- a `networkPolicy.extraIngress` or `extraEgress` rule that admits every peer: no `from`/`to` (or an empty list), an empty peer `{}`, an `ipBlock` with a world-wide CIDR, or an empty `namespaceSelector` (every namespace);
- a world-wide CIDR (any `/0`, for example `0.0.0.0/0` or `::/0`) in `ingress.allowedSourceRanges`, `networkPolicy.apiServerCidrs`, a `networkPolicy.egressRules` entry or `datastores.*.externalCidr`;
- `networkPolicy.httpsEgress.exceptCidrs: []` with `httpsEgress.enabled` (HTTPS egress would reach private and link-local ranges too);
- an enabled ingress with an empty `ingress.allowedSourceRanges`;
- a public route published without an origin-verify `value` or `existingSecret` (`publicRoute.originVerify.required: false`);
- `metricsScrape.restrictResourceNames: false` (the scraper could proxy to every Service of the namespace);
- `access.rbac.allowSecrets`, `allowExec`, `allowJobCreate` or `allowDeploymentPatch` set to `true`.

How they are handled:

- `papita.notes` lists every opt-out, for example `components.legacy.securityContext.readOnlyRootFilesystem=false`.
- Jobs inherit their component's overrides and are listed as well.
- When `environment` is `prod` or `production`, any opt-out fails the render. To allow it, also set `security.allowInsecure: true`. NOTES then announces it as allowed by that flag.
- `environment` must be one of `local`, `dev`, `ci`, `test`, `staging`, `preprod`, `prod` or `production` (case-insensitive). Any other value fails the render, so a misspelt production environment (`prd`, `prod-eu`) cannot skip the gate.
- `ingress.enabled`, `publicRoute.enabled`, `access.rbac.enabled` and the `access.rbac.allow*` flags count only when they are literally `true`: a string such as `"false"` (possible when schema validation is skipped) keeps the feature off.

## Values reference

Library defaults live in `templates/_defaults.tpl` and are deep-merged under the app's values. An explicit `false`, `0` or `""` always wins over a default.

### Release

| Key | Default | Notes |
|---|---|---|
| `environment` | `dev` | `local`, `dev`, `ci`, `test`, `staging`, `preprod`, `prod` or `production`; anything else fails. `prod` or `production` turns on the production gate |
| `nameOverride`, `fullnameOverride` | `""` | DNS-1123 labels. Names are truncated to 63 characters and keep the `-<component>` suffix |
| `app.clientId`, `app.partOf`, `app.clientLabelKey` | `""`, chart name, `papita.io/client` | Adds the label `<clientLabelKey>: <clientId>` next to `app.kubernetes.io/*`. Must be valid label values and a valid label key |
| `image.registry`, `image.owner`, `image.tag`, `image.pullPolicy` | `ghcr.io`, `""`, `""`, `IfNotPresent` | Fallbacks for each component's `image.*` |
| `imagePullSecrets` | `[{name: ghcr-pull}]` | |
| `security.*` | see Hardening defaults | Baseline only. Global weakening fails |
| `security.allowInsecure` | `false` | Allows per-component opt-outs in production |
| `hooks.style` | `helm` | `helm` (`pre-install,pre-upgrade`, which Argo CD maps to PreSync) or `argocd` (native `PreSync`/`PostSync`) |
| `persistence.storageClass` | `""` | Release-wide StorageClass. Components can override it |

### Components (`components.<name>`)

| Key | Default | Notes |
|---|---|---|
| `enabled`, `kind` | `true`, `deployment` | `kind` is `deployment` or `cronjob` |
| `image.{name,repository,registry,owner,tag,digest,pullPolicy}` | | `repository` overrides `<registry>/<owner>/<name>` |
| `command`, `args` | `[]` | |
| `port` | `0` | No port means no Service, no probes and no ingress rules |
| `service.{type,port,annotations}` | `ClusterIP`, `port` | A `type` other than `ClusterIP` is an opt-out |
| `replicas`, `strategy`, `revisionHistoryLimit` | `1`, auto, `3` | |
| `probes.{enabled,type,startup,readiness,liveness}` | `true`, `http`, `/health/live`, `/health/ready`, `/health/live` | Each probe can be a path, a map with `path`/`port`, a full probe map, or `false`. `type: tcp` switches to TCP probes |
| `metrics.{enabled,port,path}` | `false`, `9100`, `/metrics` | A separate `metrics` port on the Service, reachable through the API service proxy |
| `resources` | `{}` | Required |
| `hpa.{enabled,minReplicas,maxReplicas,targetCPUUtilizationPercentage,targetMemoryUtilizationPercentage}` | `false`, `2`, `5`, `80`, `0` | `minReplicas` ≥ 1 and `maxReplicas` ≥ `minReplicas` |
| `pdb.{enabled,minAvailable,maxUnavailable}` | `auto`, `1`, `""` | `enabled` is `auto`, `true` or `false`. The budgets are an integer or a percentage; `maxUnavailable: ""` (the default) uses `minAvailable`. Fails when the budget would block every eviction |
| `env` | `{}` | `NAME: value`, or `NAME: {secretKeyRef: …}` for `valueFrom` |
| `config` | `{}` | Non-secret settings, rendered as a ConfigMap and loaded with `envFrom`. Keys must match `^[-._a-zA-Z0-9]+$` |
| `envFromSecrets`, `envFromConfigMaps` | `[]` | Secret entries must be declared in `externalSecrets.secrets` (an unknown name fails) and resolve to `existingSecret`, `targetName` or `<fullname>-<name>` |
| `networkPolicy.{ingressFrom,egress,extraIngress,extraEgress}` | `[release]` if the component has a port, `[dns]` | See NetworkPolicy below |
| `securityContext`, `podSecurityContext`, `automountServiceAccountToken` | | Per-component opt-outs |
| `serviceAccount.{create,name,annotations}` | `true`, `<fullname>-<component>` | |
| `tmpSizeLimit`, `extraEmptyDirs.<name>.{mountPath,sizeLimit}` | `""`, `{}` | |
| `extraVolumes`, `extraVolumeMounts` | `[]` | Volume types are allowlisted (see Hardening defaults); `hostPath` always fails |
| `persistence.{enabled,size,mountPath,storageClass,accessModes}` | `false`, `1Gi`, `""`, `""`, `[ReadWriteOnce]` | `mountPath` is required, and so is a StorageClass (here or release-wide). `size` is a quantity string or an integer (bytes) |
| `terminationGracePeriodSeconds`, `lifecycle`, `priorityClassName` | `30` | |
| `topologySpread.{enabled,maxSkew,topologyKey,whenUnsatisfiable}` | `false`, `1`, `kubernetes.io/hostname`, `ScheduleAnyway` | |
| `nodeSelector`, `tolerations`, `affinity`, `podAnnotations`, `podLabels` | | `podLabels` cannot use `app.kubernetes.io/*`, `helm.sh/*` or the client label key |
| CronJob: `schedule`, `timeZone`, `suspend`, `concurrencyPolicy`, `startingDeadlineSeconds`, `successfulJobsHistoryLimit`, `failedJobsHistoryLimit`, `backoffLimit`, `activeDeadlineSeconds`, `ttlSecondsAfterFinished` | `""`, `""`, `false`, `Forbid`, `300`, `1`, `3`, `2`, `1200`, `3600` | `schedule` is required |

Component and job names must be lowercase DNS labels, must be unique across `components` and `jobs`, and cannot be a reserved NetworkPolicy token (`release`, `ingress`, `gateway`, `dns`, `database`, `redis`, `https`, `orchestrator`, `default-deny`).

### Jobs (`jobs.<name>`)

```yaml
jobs:
  migrate: { component: api, args: [migrate], hook: pre }
```

- `component` inherits that component's image, env, config, secrets, resources, security overrides and NetworkPolicy egress.
- Jobs never get ports, probes, scaling, persistence or a ServiceAccount of their own (it may not exist yet during a pre-install hook). They run with the namespace default ServiceAccount, and its token is not mounted. These keys are forced after the job's own values, and a job that sets `port`, `service`, `replicas`, `probes`, `metrics`, `hpa`, `pdb`, `persistence`, `serviceAccount`, `schedule`, `kind` or `networkPolicy.ingressFrom` fails the render (the example schema rejects them too).
- Config is inlined as `env`, because a hook Job can run before the ConfigMap exists.
- `hook` is `pre` (Helm `pre-install,pre-upgrade`, Argo CD `PreSync`) or `post`. There is no `none`: a Job outside the sync hooks has an immutable pod template, so any upgrade that changes it would fail. Use a hook, or a `kind: cronjob` component for recurring work.
- `hookWeight` defaults to `-5` and, for `pre` jobs, must be greater than `-10` (`post` jobs may use any weight). Weight `-10` is reserved for the objects a `pre` job depends on:
  - The job's own NetworkPolicy is a pre-sync hook at weight `-10`, so it isolates the job even on the first install.
  - Every secret a `pre` job loads through `envFromSecrets` must be pre-created (`existingSecret`) or come from a hook ExternalSecret (`externalSecrets.asHook` or `externalSecrets.secrets.<name>.asHook`, rendered at weight `-10`). Otherwise the render fails: a fresh install would wait on a Secret that is only created after the hooks.
- `backoffLimit`, `activeDeadlineSeconds` and `ttlSecondsAfterFinished` default to `2`, `1200` and `3600`.
- A post-sync smoke test is simply a job with `hook: post`, its own `args`, and `networkPolicy.egress: [dns, api]`.
- Changing how an object is delivered between releases needs care; see [Hook objects across upgrades and uninstall](#hook-objects-across-upgrades-and-uninstall).

### NetworkPolicy

| Key | Default |
|---|---|
| `networkPolicy.enabled` | `true` |
| `networkPolicy.dnsNamespace`, `dnsPodSelector` | `kube-system`, `{k8s-app: kube-dns}` |
| `networkPolicy.ingressController.namespace` | `ingress-nginx` |
| `networkPolicy.apiServerCidrs` | `[]`. The metrics port is opened only to these CIDRs, which is the path the API service proxy uses |
| `networkPolicy.httpsEgress.{enabled,ports,exceptCidrs}` | `false`, `[443]`, RFC 1918, CGNAT and link-local |
| `networkPolicy.orchestrator.{enabled,namespace,port,podSelector}` | `false`, `orchestrator`, `7070`, `{}` |
| `networkPolicy.egressRules.<rule>` | `{cidrs: [...], ports: [443, {port: 5432, protocol: TCP}]}` |
| `datastores.{postgres,redis}.{inCluster,externalCidr,port,podSelector}` | external, no CIDR, `5432`/`6379` |

`ingressFrom` accepts these tokens:

- `release`
- `ingress` (the ingress controller namespace)
- `gateway` (`publicRoute.gateway.namespace`)
- a component or job name

`egress` accepts these tokens:

- `dns`
- `release`
- a component name (on its port)
- `database`, `redis`
- `https` (requires `httpsEgress.enabled`)
- `orchestrator` (requires `orchestrator.enabled`)
- a `networkPolicy.egressRules` name

An unknown token fails the render. Some CNIs (for example plain flannel) do not enforce NetworkPolicy, so verify isolation with a probe pod.

### Secrets (External Secrets Operator v1)

```yaml
externalSecrets:
  enabled: true
  store: { name: <secret-store>, kind: ClusterSecretStore }   # name is REQUIRED; there is no default
  refreshInterval: 1h
  asHook: false            # true renders every ExternalSecret as a pre-sync hook at weight -10 (creationPolicy Orphan)
  secrets:
    app-runtime:
      remoteKey: /<org>/<cluster>/<app>/<env>/runtime     # dataFrom.extract
      data:                                               # optional spec.data remoteRefs
        DATABASE_URL: /<org>/<cluster>/<app>/<env>/database-url
        API_TOKEN: { key: /<org>/<cluster>/<app>/<env>/api, property: token }
      asHook: true                           # per-secret override; required when a pre hook Job loads it
      # existingSecret: pre-created-secret   # fallback: no ExternalSecret, pods use this Secret
      # targetName: app-runtime              # Kubernetes Secret name (default <fullname>-<name>)
```

The ExternalSecret and its Secret are named `<fullname>-<name>` (for example `myrel-myapp-app-runtime`), so two releases in one namespace never collide. `targetName` or `existingSecret` override that, and `envFromSecrets` resolves names the same way. The refresh interval, store name and kind, and remote keys are emitted as quoted strings.

### Routing

- **Private ingress**: `ingress.{enabled,className: nginx,host,component,paths,annotations,tls,allowedSourceRanges}`.
  - `allowedSourceRanges` becomes the ingress-nginx source allowlist annotation, so it requires `className: nginx`. Setting ranges with another class fails the render instead of being silently ignored.
  - An enabled ingress with an empty list is an opt-out, so production needs non-empty ranges (or `security.allowInsecure`).
- **Public edge**: `publicRoute.{enabled,gateway: {name: public, namespace: envoy-gateway-system, sectionName},hostnames,component,paths,annotations}`.
  - `publicRoute.originVerify.{required: true,headerName: X-Origin-Verify,existingSecret,key: origin-verify,value}`: every rule matches the origin-verify header.
  - The header value comes from `existingSecret`, read with `lookup` by `helm install`/`upgrade` against a live cluster. Alternatively, `value` can be injected at apply time; never commit it.
  - If the Secret is configured but cannot be read (offline renders, Argo CD), the HTTPRoute is **not** rendered. It fails closed.
  - `required: false` without a `value` or `existingSecret` publishes the route with no header match. That is an opt-out, so production also needs `security.allowInsecure: true`.
  - The target namespace must carry the label the Gateway admits, for example `papita.io/public-routes: "true"`.

#### Origin verify with Argo CD

Argo CD renders charts offline, so `lookup` never sees `existingSecret` and the HTTPRoute is withheld on every sync (fail closed). `charts/papita-app-example/values.prod.yaml` keeps that safe default: it references a placeholder Secret, so its route is withheld until you pick one of these:

1. **Inject the value at render time.** Keep `required: true` and have an Argo CD config management plugin read the value from your secret store and pass it as `publicRoute.originVerify.value`. Do not put it in Application `helm.parameters` or values files, because those live in git.
2. **Enforce the header at the Gateway.** Require the header in a Gateway-level policy, with its value synced into the Gateway namespace by External Secrets, and set `publicRoute.originVerify.required: false`. The HTTPRoute then renders without its own header match. The chart cannot see the Gateway policy, so this is an opt-out: production renders also need `security.allowInsecure: true`, and NOTES lists `publicRoute.originVerify.required=false`.

### Metrics and access

- `metricsScrape.{enabled: true,restrictResourceNames: true,scraperServiceAccount: {name,namespace}}` renders a Role and RoleBinding that grant `services/proxy get` to the scraper ServiceAccount.
  - With `restrictResourceNames`, the rule is limited to `<svc>`, `<svc>:<port>` and `<svc>:<portName>` for each component that has metrics. `restrictResourceNames: false` grants the proxy on every Service of the namespace and is an opt-out.
  - Prometheus scrapes `/api/v1/namespaces/<ns>/services/<svc>:<port>/proxy/metrics`.
- `access.rbac.{enabled: false,operators,viewers,allowSecrets: false,allowExec: false,allowJobCreate: false,allowDeploymentPatch: false}` renders namespaced operator and viewer Roles only, never a ClusterRole.
  - Subjects are Group names or full subject maps.
  - The viewer reads pods, logs, Services, Endpoints, events, PVCs, Deployments, ReplicaSets, Jobs, CronJobs, Ingresses and NetworkPolicies.
  - The operator also reads ConfigMaps and can delete pods and Jobs, port-forward, and scale **only this release's Deployments** (`deployments/scale` with `resourceNames`).
  - Grants that hand out Secret values are off by default, and each one is an opt-out: `allowSecrets` (`secrets get/list`), `allowExec` (`pods/exec` and `pods/attach`), `allowJobCreate` (`jobs create`, for example `kubectl create job --from=cronjob/...`) and `allowDeploymentPatch` (`deployments patch/update` on this release's Deployments, for example `kubectl rollout restart`). A flag grants only when it is literally `true`.
  - Residual risk with `allowDeploymentPatch`: editing a Deployment's pod template can mount any Secret or ServiceAccount of the namespace. Treat those operators as trusted with the namespace's Secrets, and let Argo CD self-heal revert manual drift.

## Tests

```bash
charts/papita-app-lib/tests/render-check.sh
```

The script is offline. It copies the charts to a temp dir, vendors the `file://` dependency with `--skip-refresh`, and needs `helm` v3.16+ and mikefarah `yq` v4. It checks four things:

- **Every overlay of the example chart** (dev, preprod, prod) passes `helm lint --strict` and templates, and:
  - every pod has `runAsNonRoot`, UID/GID 10001, `fsGroup`, seccomp `RuntimeDefault`, `readOnlyRootFilesystem`, `drop: [ALL]`, a `/tmp` emptyDir with a size limit, complete resources and a digest-pinned image, with no sysctls, pod or container AppArmor/SELinux overrides, `procMount`, `privileged`, `capabilities.add`, container UID/GID 0, Windows HostProcess, host namespaces, projected ServiceAccount tokens or volume types outside the allowlist;
  - each overlay has a default-deny policy plus one NetworkPolicy per component;
  - the migration Job is exactly a `pre-install,pre-upgrade` or `PreSync` hook, and its NetworkPolicy and the ExternalSecrets it loads are pre hooks at weight `-10`;
  - RBAC has no ClusterRole, no wildcards, no Secret/exec/attach/Job-create/Deployment-patch grants by default, and `deployments/scale` and `services/proxy` rules carry `resourceNames`;
  - ExternalSecrets are ESO v1 with a named store and release-prefixed targets, every Ingress is `nginx` with a source allowlist, Services are `ClusterIP`, PDBs leave room for evictions and HPA bounds are sane;
  - nothing is `:latest`, every object has the client label, and `/metrics` never appears on ingress.
- **Unsafe values fail in the library** (schema validation skipped so the library's own error is matched): `latest`, missing or malformed pins, missing resources, persistence without a StorageClass, global opt-outs, every production opt-out (AppArmor, SELinux types outside the baseline allowlist such as `container_runtime_t`, SELinux `user`/`role`, sysctls, `procMount`, `privileged`, `capabilities.add`, token automount, projected token volumes, probe and lifecycle hosts, UID/GID 0, Windows HostProcess, Service type, empty or world-wide ingress allowlists, world-wide `apiServerCidrs`/`egressRules`/datastore CIDRs, empty `httpsEgress.exceptCidrs`, allow-all `extraIngress`/`extraEgress` rules, unrestricted metrics proxy RBAC, a public route without origin verify, RBAC grants) without `allowInsecure`, unknown `environment` values, jobs that set `serviceAccount`, `persistence`, `port`, `probes` or `networkPolicy.ingressFrom`, `hostPath`/NFS volumes in any environment, a pre hook Job with a non-hook ExternalSecret or a weight ≤ -10, `hook: none`, ConfigMap key injection, YAML injection through a newline in every class of emitted scalar (names, class names, label keys and values, enums, quantities, PDB budgets), a non-nginx allowlist, PDB/HPA bounds (including percentages that round up to the replica count), reserved pod labels, unknown `envFromSecrets`, reserved, duplicate or invalid names, a missing store name, a public route without origin verify, `/metrics` on ingress, an unknown egress token and a CronJob without a schedule.
- **The example's `values.schema.json` rejects** unknown keys (for example `ingress.allowedSourceRange` or an unknown `access.rbac` flag), the tag `latest`, malformed digests, `hpa.minReplicas: 0`, newlines in names and label keys, malformed PDB budgets, a `pre` hook weight of `-10`, an unknown `environment`, and job keys the library forces (`serviceAccount`, `persistence`, `port`, `networkPolicy.ingressFrom`).
- **Positive cases render**: the PVC (also with an integer `persistence.size`), opt-outs announced in NOTES, allowlisted volumes (a `downwardAPI` projection in production; a token projection only with `allowInsecure`), baseline SELinux types, a scoped `extraEgress` rule, `pdb.maxUnavailable: ""`, jobs that inherit no ServiceAccount, persistence or ports, `enabled: "false"` strings that render nothing, the `existingSecret` and `targetName` overrides, release-prefixed secret names, hook ordering with a global `asHook`, quoted ExternalSecret fields, boolean fields that render only as `true`/`false`, the operator opt-in grants (Deployment patch included), custom pod labels, percentage PDBs, `post` hook weights below `-9`, the HTTPRoute header match (using a value generated at runtime), the prod overlay's fail-closed route, a production route without origin verify only with `allowInsecure`, and 63-character names.

> **Status: planned.** Strict kubeconform and checkov runs on the rendered output (see `docs/architecture/platform.md`) are not wired into CI yet. Run them locally on top of this script until they are.

## Caveats

- `pre` hook Jobs run before the release's regular objects are created or updated, on installs **and** upgrades. Their own NetworkPolicy is therefore a hook at weight `-10` and is recreated before every run, so the current policy applies even on the first install, before the release default deny exists. The policy is kept between syncs (it only selects the Job's pods) and, like every Helm hook, is not removed by `helm uninstall`.
- Hook ExternalSecrets are recreated on every sync with `creationPolicy: Orphan`, so their Secret survives in between. On the first install the Job's pod waits (`CreateContainerConfigError`, retried by the kubelet) until External Secrets has synced the Secret, within `activeDeadlineSeconds`.

### Hook objects across upgrades and uninstall

These follow from Helm hook semantics, not from this library; with Argo CD, check how your sync hooks and pruning treat the same objects:

- **Switching an object between hook and regular.** Setting or clearing `asHook` (globally or per secret), or switching a job between `pre` and `post`, changes whether an object with the **same name** is a hook. Regular objects are owned by the release, hooks are not:
  - hook → regular (for example `asHook: true` → `false`, or a job `pre` → `post`, which turns its NetworkPolicy into a regular object): the next upgrade tries to create an object that already exists without release ownership metadata, and Helm refuses to adopt it. Delete the old hook object (the ExternalSecret, or the job's NetworkPolicy) right before that upgrade, or rename it (`targetName` for secrets).
  - regular → hook (for example `asHook: false` → `true`): the upgrade runs the hooks first, then deletes the objects that left the release's regular manifest. Because the old regular object and the new hook share a name, that deletion can remove the hook object that was just created, and an ExternalSecret with `creationPolicy: Owner` takes its Secret with it when it goes. Give the hook object a new name (`targetName`), or run a second sync and check that the ExternalSecret and its Secret exist afterwards.
  - Pods that load the Secret keep running across the switch, but a Job that starts while the Secret is missing waits in `CreateContainerConfigError` until `activeDeadlineSeconds`.
- **`helm uninstall` leaves hook objects behind.** Hook ExternalSecrets, the Secrets they created with `creationPolicy: Orphan`, and the NetworkPolicies of `pre` hook Jobs are not deleted. After uninstalling, delete them by label, for example `kubectl delete externalsecret,networkpolicy -l app.kubernetes.io/instance=<release>` and the Secrets named `<fullname>-<name>` (or your `targetName`s).
- An `existingSecret` origin-verify value can only be resolved by `helm install`/`upgrade` against a cluster. With Argo CD, see [Origin verify with Argo CD](#origin-verify-with-argo-cd).
