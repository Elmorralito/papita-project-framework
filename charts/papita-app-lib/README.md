# papita-app-lib

A Helm **library** chart (`type: library`) that renders application workloads that are hardened by default ([ADR-0009](../../docs/adr/0009-helm-library-chart.md)). You describe the workloads as component dictionaries in values. The library renders Deployments, CronJobs, migration Jobs, Services, ServiceAccounts, HPAs, PDBs, NetworkPolicies, ExternalSecrets, an Ingress, a Gateway API HTTPRoute and the metrics RBAC.

The cluster-facing defaults follow the *Cluster contract* in [`docs/architecture/platform.md`](../../docs/architecture/platform.md). To target a different cluster, change the values overlay, never the templates.

## Usage

`Chart.yaml` of the app chart:

```yaml
apiVersion: v2
name: my-app
type: application
version: 0.1.0
appVersion: "0.1.0"
dependencies:
  - name: papita-app-lib
    version: 0.1.0
    repository: oci://ghcr.io/elmorralito/charts   # or file://../papita-app-lib inside this repo
```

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
| Helpers | | `papita.fullname`, `papita.componentFullname` (63-char safe), `papita.labels`, `papita.selectorLabels`, `papita.image`, `papita.podAnnotations`, `papita.secretName`, `papita.values`, `papita.effective` |

## Hardening defaults

Every pod the library renders gets the same hardened spec, whether it belongs to a Deployment, a Job or a CronJob:

| Setting | Default |
|---|---|
| Pod `securityContext` | `runAsNonRoot: true`, `runAsUser: 10001`, `runAsGroup: 10001`, `fsGroup: 10001`, `seccompProfile.type: RuntimeDefault` |
| Container `securityContext` | `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true`, `privileged: false`, `capabilities.drop: [ALL]` |
| `/tmp` | Always mounted as an `emptyDir` with `sizeLimit` (`security.tmpSizeLimit`, default `64Mi`). It cannot be disabled. Add more writable paths with `extraEmptyDirs` |
| ServiceAccount token | Not mounted (`automountServiceAccountToken: false` on the pod and on the ServiceAccount) |
| `enableServiceLinks` | `false` |
| `terminationGracePeriodSeconds` | `30` |
| Probes | startup and liveness `GET /health/live`, readiness `GET /health/ready` on the `http` port. Components without a port get no probes |
| Resources | **Required.** The render fails unless `requests.cpu`, `requests.memory` and `limits.memory` are all set |
| Images | **Pinned.** The render fails on an empty tag with no digest, on the tag `latest`, or on a malformed digest. `image.digest` is preferred |
| NetworkPolicy | On. A release-wide default deny covers ingress and egress, and each component and job gets its own allow policy |
| PDB | `pdb.enabled: auto` renders a PDB only when `replicas` (or `hpa.minReplicas`) is greater than 1 |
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

- `papita.notes` lists every opt-out, for example `components.legacy.securityContext.readOnlyRootFilesystem=false`.
- Jobs inherit their component's overrides and are listed as well.
- When `environment` is `prod` or `production`, any opt-out fails the render, including `networkPolicy.enabled: false`. To allow it, also set `security.allowInsecure: true`. NOTES then announces it as allowed by that flag.

## Values reference

Library defaults live in `templates/_defaults.tpl` and are deep-merged under the app's values. An explicit `false`, `0` or `""` always wins over a default.

### Release

| Key | Default | Notes |
|---|---|---|
| `environment` | `dev` | `prod` or `production` turns on the production gate |
| `nameOverride`, `fullnameOverride` | `""` | Names are truncated to 63 characters and keep the `-<component>` suffix |
| `app.clientId`, `app.partOf`, `app.clientLabelKey` | `""`, chart name, `papita.io/client` | Adds the label `<clientLabelKey>: <clientId>` next to `app.kubernetes.io/*` |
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
| `service.{type,port,annotations}` | `ClusterIP`, `port` | |
| `replicas`, `strategy`, `revisionHistoryLimit` | `1`, auto, `3` | |
| `probes.{enabled,type,startup,readiness,liveness}` | `true`, `http`, `/health/live`, `/health/ready`, `/health/live` | Each probe can be a path, a map with `path`/`port`, a full probe map, or `false`. `type: tcp` switches to TCP probes |
| `metrics.{enabled,port,path}` | `false`, `9100`, `/metrics` | A separate `metrics` port on the Service, reachable through the API service proxy |
| `resources` | `{}` | Required |
| `hpa.{enabled,minReplicas,maxReplicas,targetCPUUtilizationPercentage,targetMemoryUtilizationPercentage}` | `false`, `2`, `5`, `80`, `0` | |
| `pdb.{enabled,minAvailable,maxUnavailable}` | `auto`, `1`, `""` | `enabled` is `auto`, `true` or `false` |
| `env` | `{}` | `NAME: value`, or `NAME: {secretKeyRef: …}` for `valueFrom` |
| `config` | `{}` | Non-secret settings, rendered as a ConfigMap and loaded with `envFrom` |
| `envFromSecrets`, `envFromConfigMaps` | `[]` | Secret entries are `externalSecrets.secrets` names, resolved to the target name or `existingSecret` |
| `networkPolicy.{ingressFrom,egress,extraIngress,extraEgress}` | `[release]` if the component has a port, `[dns]` | See NetworkPolicy below |
| `securityContext`, `podSecurityContext`, `automountServiceAccountToken` | | Per-component opt-outs |
| `serviceAccount.{create,name,annotations}` | `true`, `<fullname>-<component>` | |
| `tmpSizeLimit`, `extraEmptyDirs.<name>.{mountPath,sizeLimit}` | `""`, `{}` | |
| `extraVolumes`, `extraVolumeMounts` | `[]` | |
| `persistence.{enabled,size,mountPath,storageClass,accessModes}` | `false`, `1Gi`, `""`, `""`, `[ReadWriteOnce]` | `mountPath` is required, and so is a StorageClass (here or release-wide) |
| `terminationGracePeriodSeconds`, `lifecycle`, `priorityClassName` | `30` | |
| `topologySpread.{enabled,maxSkew,topologyKey,whenUnsatisfiable}` | `false`, `1`, `kubernetes.io/hostname`, `ScheduleAnyway` | |
| `nodeSelector`, `tolerations`, `affinity`, `podAnnotations`, `podLabels` | | |
| CronJob: `schedule`, `timeZone`, `suspend`, `concurrencyPolicy`, `startingDeadlineSeconds`, `successfulJobsHistoryLimit`, `failedJobsHistoryLimit`, `backoffLimit`, `activeDeadlineSeconds`, `ttlSecondsAfterFinished` | `""`, `""`, `false`, `Forbid`, `300`, `1`, `3`, `2`, `1200`, `3600` | `schedule` is required |

Component and job names must be lowercase DNS labels, must be unique across `components` and `jobs`, and cannot be a reserved NetworkPolicy token (`release`, `ingress`, `gateway`, `dns`, `database`, `redis`, `https`, `orchestrator`, `default-deny`).

### Jobs (`jobs.<name>`)

```yaml
jobs:
  migrate: { component: api, args: [migrate], hook: pre }
```

- `component` inherits that component's image, env, config, secrets, resources, security overrides and NetworkPolicy egress.
- Jobs never get ports, probes, scaling, persistence or a ServiceAccount of their own (it may not exist yet during a pre-install hook). They run with the namespace default ServiceAccount, and its token is not mounted.
- Config is inlined as `env`, because a hook Job can run before the ConfigMap exists.
- `hook` is `pre`, `post` or `none`. `hookWeight` defaults to `-5`.
- `backoffLimit`, `activeDeadlineSeconds` and `ttlSecondsAfterFinished` default to `2`, `1200` and `3600`.
- A post-sync smoke test is simply a job with `hook: post`, its own `args`, and `networkPolicy.egress: [dns, api]`.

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
  asHook: false            # true renders the ExternalSecret as a pre-sync hook (creationPolicy Orphan)
  secrets:
    app-runtime:
      remoteKey: /<org>/<cluster>/<app>/<env>/runtime     # dataFrom.extract
      data:                                               # optional spec.data remoteRefs
        DATABASE_URL: /<org>/<cluster>/<app>/<env>/database-url
        API_TOKEN: { key: /<org>/<cluster>/<app>/<env>/api, property: token }
      # existingSecret: pre-created-secret   # fallback: no ExternalSecret, pods use this Secret
      # targetName: app-runtime              # Kubernetes Secret name
```

### Routing

- **Private ingress**: `ingress.{enabled,className: nginx,host,component,paths,annotations,tls,allowedSourceRanges}`. `allowedSourceRanges` becomes the ingress-nginx source allowlist annotation.
- **Public edge**: `publicRoute.{enabled,gateway: {name: public, namespace: envoy-gateway-system, sectionName},hostnames,component,paths,annotations}`.
  - `publicRoute.originVerify.{required: true,headerName: X-Origin-Verify,existingSecret,key: origin-verify,value}`: every rule matches the origin-verify header.
  - The header value comes from `existingSecret`, read with `lookup` at install time against a live cluster. Alternatively, `value` can be injected at apply time; never commit it.
  - If the Secret is configured but cannot be read (offline renders, Argo CD), the HTTPRoute is **not** rendered. It fails closed.
  - The target namespace must carry the label the Gateway admits, for example `papita.io/public-routes: "true"`.

### Metrics and access

- `metricsScrape.{enabled: true,restrictResourceNames: true,scraperServiceAccount: {name,namespace}}` renders a Role and RoleBinding that grant `services/proxy get` to the scraper ServiceAccount.
  - With `restrictResourceNames`, the rule is limited to `<svc>`, `<svc>:<port>` and `<svc>:<portName>` for each component that has metrics.
  - Prometheus scrapes `/api/v1/namespaces/<ns>/services/<svc>:<port>/proxy/metrics`.
- `access.rbac.{enabled: false,operators,viewers,allowSecrets: false}` renders namespaced operator and viewer Roles only, never a ClusterRole.
  - Subjects are Group names or full subject maps.

## Tests

```bash
charts/papita-app-lib/tests/render-check.sh
```

The script is offline. It copies the charts to a temp dir, vendors the `file://` dependency with `--skip-refresh`, and needs `helm` and mikefarah `yq` v4. It checks three things:

- **Every overlay of the example chart** (dev, preprod, prod) lints and templates. Every pod has `runAsNonRoot`, UID/GID 10001, `fsGroup`, seccomp `RuntimeDefault`, `readOnlyRootFilesystem`, `drop: [ALL]`, a `/tmp` emptyDir with a size limit, complete resources and a digest-pinned image. Each overlay has a default-deny policy plus one NetworkPolicy per component. Nothing is `:latest`, every object has the client label, and `/metrics` never appears on ingress.
- **Unsafe values fail to render**:
  - a `latest` tag;
  - a missing pin;
  - missing resources;
  - persistence without a StorageClass;
  - global opt-outs;
  - production opt-outs without `allowInsecure`;
  - a missing secret store name;
  - a public route without origin verify;
  - `/metrics` on ingress;
  - an unknown egress token;
  - a CronJob without a schedule.
- **Positive cases render**: the PVC, a per-component opt-out with its NOTES announcement, the `existingSecret` fallback, the HTTPRoute header match (using a value generated at runtime), the fail-closed route, and 63-character names.

Strict kubeconform and checkov runs (see `docs/architecture/platform.md`) belong in CI on top of this script.

## Caveats

- Hook Jobs run before the release's regular objects exist. On the first install, the Job's own NetworkPolicy and the default deny are not in place yet. On upgrades they are, so the Job's egress must cover what the migration needs.
- An `existingSecret` origin-verify value can only be resolved by `helm install`/`upgrade` against a cluster. With Argo CD, inject `publicRoute.originVerify.value` at apply time, or set `required: false` and enforce the header at the Gateway.
