{{/*
Service for a component with a port and/or metrics. Ports: "http" (service.port or port) and
"metrics" (only when metrics.enabled and on a different port; reachable via the API service proxy).
Call with: (dict "root" $ "name" "api" ["component" .Values.components.api]).
*/}}
{{- define "papita.service" -}}
{{- $r := include "papita.resolve" . | fromJson -}}
{{- $root := .root -}}
{{- $c := $r.c -}}
{{- $ports := list -}}
{{- if $c.port -}}
{{- $ports = append $ports (dict "name" "http" "port" (int ($c.service.port | default $c.port)) "targetPort" "http" "protocol" "TCP") -}}
{{- end -}}
{{- if and $c.metrics.enabled (ne (int $c.metrics.port) (int $c.port)) -}}
{{- $ports = append $ports (dict "name" "metrics" "port" (int $c.metrics.port) "targetPort" "metrics" "protocol" "TCP") -}}
{{- end -}}
{{- if and $c.enabled (not $c._job) (eq (toString $c.kind) "deployment") $ports }}
---
apiVersion: v1
kind: Service
metadata:
  name: {{ $c._full | quote }}
  labels:
    {{- include "papita.labels" (dict "root" $root "name" $c._name) | nindent 4 }}
  {{- with $c.service.annotations }}
  annotations:
    {{- toYaml . | nindent 4 }}
  {{- end }}
spec:
  type: {{ $c.service.type | default "ClusterIP" | quote }}
  selector:
    {{- include "papita.selectorLabels" (dict "root" $root "name" $c._name) | nindent 4 }}
  ports:
    {{- toYaml $ports | nindent 4 }}
{{- end }}
{{- end -}}

{{/*
ServiceAccount per component (serviceAccount.create, default true). The token is never automounted
from the ServiceAccount; a component that needs it opts in with automountServiceAccountToken: true.
Call with: (dict "root" $ "name" "api" ["component" .Values.components.api]).
*/}}
{{- define "papita.serviceaccount" -}}
{{- $r := include "papita.resolve" . | fromJson -}}
{{- $root := .root -}}
{{- $c := $r.c -}}
{{- if and $c.enabled (not $c._job) $c.serviceAccount.create }}
---
apiVersion: v1
kind: ServiceAccount
metadata:
  name: {{ $c.serviceAccount.name | default $c._full | quote }}
  labels:
    {{- include "papita.labels" (dict "root" $root "name" $c._name) | nindent 4 }}
  {{- with $c.serviceAccount.annotations }}
  annotations:
    {{- toYaml . | nindent 4 }}
  {{- end }}
automountServiceAccountToken: false
{{- end }}
{{- end -}}

{{/*
ConfigMap from components.<name>.config (non-secret settings), loaded with envFrom.
Call with: (dict "root" $ "name" "api" ["component" .Values.components.api]).
*/}}
{{- define "papita.configmap" -}}
{{- $r := include "papita.resolve" . | fromJson -}}
{{- $root := .root -}}
{{- $c := $r.c -}}
{{- if and $c.enabled (not $c._job) $c.config }}
{{- include "papita.validate.configKeys" (dict "c" $c) -}}
{{- $data := dict -}}
{{- range $k, $val := $c.config -}}
{{- $_ := set $data $k (toString $val) -}}
{{- end }}
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: {{ $c._full | quote }}
  labels:
    {{- include "papita.labels" (dict "root" $root "name" $c._name) | nindent 4 }}
data:
  {{- toYaml $data | nindent 2 }}
{{- end }}
{{- end -}}

{{/* Fail unless every config key is a valid ConfigMap key (^[-._a-zA-Z0-9]+$). Call with: (dict "c" $component). */}}
{{- define "papita.validate.configKeys" -}}
{{- range $k := keys (.c.config | default dict) | sortAlpha -}}
{{- if not (regexMatch "^[-._a-zA-Z0-9]+$" $k) -}}
{{- fail (printf "papita: %s.config key %q is not a valid ConfigMap key (^[-._a-zA-Z0-9]+$)" $.c._path $k) -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/* StorageClass for a component's persistence; fails when none is set (there is no default). Call with: (dict "v" $values "c" $component). */}}
{{- define "papita.persistence.storageClass" -}}
{{- $sc := .c.persistence.storageClass | default .v.persistence.storageClass -}}
{{- if not $sc -}}
{{- fail (printf "papita: %s.persistence.enabled requires persistence.storageClass (or %s.persistence.storageClass); there is no default because clusters often have no default StorageClass" .c._path .c._path) -}}
{{- end -}}
{{- $sc -}}
{{- end -}}

{{/*
PersistentVolumeClaim <component>-data when persistence.enabled.
Call with: (dict "root" $ "name" "api" ["component" .Values.components.api]).
*/}}
{{- define "papita.pvc" -}}
{{- $r := include "papita.resolve" . | fromJson -}}
{{- $root := .root -}}
{{- $v := $r.v -}}
{{- $c := $r.c -}}
{{- if and $c.enabled (not $c._job) $c.persistence.enabled }}
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: {{ printf "%s-data" $c._full | quote }}
  labels:
    {{- include "papita.labels" (dict "root" $root "name" $c._name) | nindent 4 }}
spec:
  storageClassName: {{ include "papita.persistence.storageClass" (dict "v" $v "c" $c) | quote }}
  accessModes:
    {{- toYaml $c.persistence.accessModes | nindent 4 }}
  resources:
    requests:
      storage: {{ include "papita.util.quantity" $c.persistence.size | quote }}
{{- end }}
{{- end -}}

{{/*
HorizontalPodAutoscaler (autoscaling/v2) when hpa.enabled.
Call with: (dict "root" $ "name" "api" ["component" .Values.components.api]).
*/}}
{{- define "papita.hpa" -}}
{{- $r := include "papita.resolve" . | fromJson -}}
{{- $root := .root -}}
{{- $c := $r.c -}}
{{- if and $c.enabled (eq (toString $c.kind) "deployment") $c.hpa.enabled }}
{{- if lt (int $c.hpa.minReplicas) 1 -}}
{{- fail (printf "papita: %s.hpa.minReplicas must be >= 1" $c._path) -}}
{{- end -}}
{{- if lt (int $c.hpa.maxReplicas) (int $c.hpa.minReplicas) -}}
{{- fail (printf "papita: %s.hpa.maxReplicas must be >= hpa.minReplicas" $c._path) -}}
{{- end -}}
{{- $metrics := list -}}
{{- if $c.hpa.targetCPUUtilizationPercentage -}}
{{- $metrics = append $metrics (dict "type" "Resource" "resource" (dict "name" "cpu" "target" (dict "type" "Utilization" "averageUtilization" (int $c.hpa.targetCPUUtilizationPercentage)))) -}}
{{- end -}}
{{- if $c.hpa.targetMemoryUtilizationPercentage -}}
{{- $metrics = append $metrics (dict "type" "Resource" "resource" (dict "name" "memory" "target" (dict "type" "Utilization" "averageUtilization" (int $c.hpa.targetMemoryUtilizationPercentage)))) -}}
{{- end -}}
{{- if not $metrics -}}
{{- fail (printf "papita: %s.hpa needs targetCPUUtilizationPercentage and/or targetMemoryUtilizationPercentage" $c._path) -}}
{{- end }}
---
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: {{ $c._full | quote }}
  labels:
    {{- include "papita.labels" (dict "root" $root "name" $c._name) | nindent 4 }}
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: {{ $c._full | quote }}
  minReplicas: {{ int $c.hpa.minReplicas }}
  maxReplicas: {{ int $c.hpa.maxReplicas }}
  metrics:
    {{- toYaml $metrics | nindent 4 }}
{{- end }}
{{- end -}}

{{/*
PodDisruptionBudget. pdb.enabled: auto (default; only when replicas or hpa.minReplicas > 1), true or false.
minAvailable / maxUnavailable must be a non-negative integer or a percentage ("50%"). Fails when the
budget could never allow an eviction, because that blocks node drains: maxUnavailable 0 or 0%, or a
minAvailable that reaches the replica count (a percentage is rounded up like the disruption
controller does, so any percentage above 0% blocks a single replica).
Call with: (dict "root" $ "name" "api" ["component" .Values.components.api]).
*/}}
{{- define "papita.pdb" -}}
{{- $r := include "papita.resolve" . | fromJson -}}
{{- $root := .root -}}
{{- $c := $r.c -}}
{{- $mode := toString $c.pdb.enabled -}}
{{- $replicas := int $c.replicas -}}
{{- if $c.hpa.enabled -}}
{{- $replicas = int $c.hpa.minReplicas -}}
{{- end -}}
{{- $on := or (eq $mode "true") (and (eq $mode "auto") (gt $replicas 1)) -}}
{{- if and $c.enabled (eq (toString $c.kind) "deployment") $on }}
{{- $field := "minAvailable" -}}
{{- $raw := toString $c.pdb.minAvailable -}}
{{- if ne (toString $c.pdb.maxUnavailable) "" -}}
{{- $field = "maxUnavailable" -}}
{{- $raw = toString $c.pdb.maxUnavailable -}}
{{- end -}}
{{- if not (regexMatch "^[0-9]+%?$" $raw) -}}
{{- fail (printf "papita: %s.pdb.%s=%q must be a non-negative integer or a percentage such as 50%%" $c._path $field $raw) -}}
{{- end -}}
{{- $isPercent := hasSuffix "%" $raw -}}
{{- $n := int (trimSuffix "%" $raw) -}}
{{- if eq $field "maxUnavailable" -}}
{{- if eq $n 0 -}}
{{- fail (printf "papita: %s.pdb.maxUnavailable=%s would block every eviction and node drain" $c._path $raw) -}}
{{- end -}}
{{- else -}}
{{- $needed := $n -}}
{{- if $isPercent -}}
{{- $needed = div (add (mul $n $replicas) 99) 100 -}}
{{- end -}}
{{- if ge (int $needed) $replicas -}}
{{- fail (printf "papita: %s.pdb.minAvailable=%s with %d replica(s) would block every eviction and node drain; raise replicas (or hpa.minReplicas), set pdb.maxUnavailable, or use pdb.enabled=auto" $c._path $raw $replicas) -}}
{{- end -}}
{{- end }}
---
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata:
  name: {{ $c._full | quote }}
  labels:
    {{- include "papita.labels" (dict "root" $root "name" $c._name) | nindent 4 }}
spec:
  {{ $field }}: {{ if $isPercent }}{{ $raw | quote }}{{ else }}{{ $n }}{{ end }}
  selector:
    matchLabels:
      {{- include "papita.selectorLabels" (dict "root" $root "name" $c._name) | nindent 6 }}
{{- end }}
{{- end -}}
