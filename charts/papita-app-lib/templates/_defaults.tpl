{{/*
Release-wide defaults. Consumer values are deep-merged on top with "papita.util.merge",
so an explicit false/0/"" in values always wins over these defaults.
*/}}
{{- define "papita.defaults" -}}
environment: dev
nameOverride: ""
fullnameOverride: ""
app:
  clientId: ""
  partOf: ""
  clientLabelKey: papita.io/client
image:
  registry: ghcr.io
  owner: ""
  tag: ""
  pullPolicy: IfNotPresent
imagePullSecrets:
  - name: ghcr-pull
security:
  allowInsecure: false
  podSecurityContext:
    runAsNonRoot: true
    runAsUser: 10001
    runAsGroup: 10001
    fsGroup: 10001
    fsGroupChangePolicy: OnRootMismatch
    seccompProfile:
      type: RuntimeDefault
  containerSecurityContext:
    allowPrivilegeEscalation: false
    readOnlyRootFilesystem: true
    privileged: false
    capabilities:
      drop:
        - ALL
  automountServiceAccountToken: false
  tmpEmptyDir: true
  tmpSizeLimit: 64Mi
hooks:
  style: helm
components: {}
jobs: {}
persistence:
  storageClass: ""
ingress:
  enabled: false
  className: nginx
  host: ""
  component: web
  paths: []
  annotations: {}
  tls: []
  allowedSourceRanges: []
publicRoute:
  enabled: false
  gateway:
    name: public
    namespace: envoy-gateway-system
    sectionName: ""
  hostnames: []
  component: web
  paths: []
  annotations: {}
  originVerify:
    required: true
    headerName: X-Origin-Verify
    value: ""
    existingSecret: ""
    key: origin-verify
externalSecrets:
  enabled: true
  asHook: false
  store:
    name: ""
    kind: ClusterSecretStore
  refreshInterval: 1h
  secrets: {}
networkPolicy:
  enabled: true
  dnsNamespace: kube-system
  dnsPodSelector:
    k8s-app: kube-dns
  ingressController:
    namespace: ingress-nginx
  apiServerCidrs: []
  httpsEgress:
    enabled: false
    ports:
      - 443
    exceptCidrs:
      - 10.0.0.0/8  # papita: allow-secret (egress deny range)
      - 172.16.0.0/12  # papita: allow-secret (egress deny range)
      - 192.168.0.0/16  # papita: allow-secret (egress deny range)
      - 100.64.0.0/10  # papita: allow-secret (egress deny range)
      - 169.254.0.0/16
  orchestrator:
    enabled: false
    namespace: orchestrator
    port: 7070
    podSelector: {}
  egressRules: {}
datastores:
  postgres:
    inCluster: false
    externalCidr: ""
    port: 5432
    podSelector:
      app.kubernetes.io/component: postgres
  redis:
    inCluster: false
    externalCidr: ""
    port: 6379
    podSelector:
      app.kubernetes.io/component: redis
metricsScrape:
  enabled: true
  restrictResourceNames: true
  scraperServiceAccount:
    name: ""
    namespace: ""
access:
  rbac:
    enabled: false
    operators: []
    viewers: []
    allowSecrets: false
    allowExec: false
    allowJobCreate: false
    allowDeploymentPatch: false
{{- end -}}

{{/* Per-component defaults (components.<name>). */}}
{{- define "papita.defaults.component" -}}
enabled: true
kind: deployment
image: {}
command: []
args: []
port: 0
service:
  type: ClusterIP
  port: 0
  annotations: {}
replicas: 1
revisionHistoryLimit: 3
strategy: {}
probes:
  enabled: true
  type: http
  startup: /health/live
  readiness: /health/ready
  liveness: /health/live
metrics:
  enabled: false
  port: 9100
  path: /metrics
resources: {}
hpa:
  enabled: false
  minReplicas: 2
  maxReplicas: 5
  targetCPUUtilizationPercentage: 80
  targetMemoryUtilizationPercentage: 0
pdb:
  enabled: auto
  minAvailable: 1
  maxUnavailable: ""
env: {}
config: {}
envFromSecrets: []
envFromConfigMaps: []
networkPolicy:
  egress:
    - dns
  extraIngress: []
  extraEgress: []
securityContext: {}
podSecurityContext: {}
serviceAccount:
  create: true
  name: ""
  annotations: {}
tmpSizeLimit: ""
extraEmptyDirs: {}
extraVolumes: []
extraVolumeMounts: []
persistence:
  enabled: false
  size: 1Gi
  mountPath: ""
  storageClass: ""
  accessModes:
    - ReadWriteOnce
terminationGracePeriodSeconds: 30
topologySpread:
  enabled: false
  maxSkew: 1
  topologyKey: kubernetes.io/hostname
  whenUnsatisfiable: ScheduleAnyway
nodeSelector: {}
tolerations: []
affinity: {}
podAnnotations: {}
podLabels: {}
lifecycle: {}
priorityClassName: ""
schedule: ""
timeZone: ""
suspend: false
concurrencyPolicy: Forbid
startingDeadlineSeconds: 300
successfulJobsHistoryLimit: 1
failedJobsHistoryLimit: 3
backoffLimit: 2
activeDeadlineSeconds: 1200
ttlSecondsAfterFinished: 3600
{{- end -}}

{{/* Per-job defaults (jobs.<name>), applied after the inherited component. */}}
{{- define "papita.defaults.job" -}}
enabled: true
kind: job
hook: pre
hookWeight: -5
backoffLimit: 2
activeDeadlineSeconds: 1200
ttlSecondsAfterFinished: 3600
{{- end -}}
