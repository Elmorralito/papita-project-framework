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
  name: {{ $c._full }}
  labels:
    {{- include "papita.labels" (dict "root" $root "name" $c._name) | nindent 4 }}
  {{- with $c.service.annotations }}
  annotations:
    {{- toYaml . | nindent 4 }}
  {{- end }}
spec:
  type: {{ $c.service.type | default "ClusterIP" }}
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
  name: {{ $c.serviceAccount.name | default $c._full }}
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
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: {{ $c._full }}
  labels:
    {{- include "papita.labels" (dict "root" $root "name" $c._name) | nindent 4 }}
data:
  {{- range $k := keys $c.config | sortAlpha }}
  {{ $k }}: {{ index $c.config $k | toString | quote }}
  {{- end }}
{{- end }}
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
  name: {{ printf "%s-data" $c._full }}
  labels:
    {{- include "papita.labels" (dict "root" $root "name" $c._name) | nindent 4 }}
spec:
  storageClassName: {{ include "papita.persistence.storageClass" (dict "v" $v "c" $c) }}
  accessModes:
    {{- toYaml $c.persistence.accessModes | nindent 4 }}
  resources:
    requests:
      storage: {{ $c.persistence.size }}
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
  name: {{ $c._full }}
  labels:
    {{- include "papita.labels" (dict "root" $root "name" $c._name) | nindent 4 }}
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: {{ $c._full }}
  minReplicas: {{ int $c.hpa.minReplicas }}
  maxReplicas: {{ int $c.hpa.maxReplicas }}
  metrics:
    {{- toYaml $metrics | nindent 4 }}
{{- end }}
{{- end -}}

{{/*
PodDisruptionBudget. pdb.enabled: auto (default; only when replicas or hpa.minReplicas > 1), true or false.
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
---
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata:
  name: {{ $c._full }}
  labels:
    {{- include "papita.labels" (dict "root" $root "name" $c._name) | nindent 4 }}
spec:
  {{- if ne (toString $c.pdb.maxUnavailable) "" }}
  maxUnavailable: {{ $c.pdb.maxUnavailable }}
  {{- else }}
  minAvailable: {{ $c.pdb.minAvailable }}
  {{- end }}
  selector:
    matchLabels:
      {{- include "papita.selectorLabels" (dict "root" $root "name" $c._name) | nindent 6 }}
{{- end }}
{{- end -}}
