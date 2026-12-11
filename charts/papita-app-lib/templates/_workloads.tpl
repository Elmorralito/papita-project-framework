{{/*
Deployment for a component with kind=deployment (the default).
Call with: (dict "root" $ "name" "api" ["component" .Values.components.api]).
*/}}
{{- define "papita.deployment" -}}
{{- $r := include "papita.resolve" . | fromJson -}}
{{- $root := .root -}}
{{- $v := $r.v -}}
{{- $c := $r.c -}}
{{- if and $c.enabled (eq (toString $c.kind) "deployment") }}
{{- $strategy := $c.strategy -}}
{{- if not $strategy -}}
{{- if $c.persistence.enabled -}}
{{- $strategy = dict "type" "Recreate" -}}
{{- else -}}
{{- $strategy = dict "type" "RollingUpdate" "rollingUpdate" (dict "maxUnavailable" 0 "maxSurge" 1) -}}
{{- end -}}
{{- end }}
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ $c._full }}
  labels:
    {{- include "papita.labels" (dict "root" $root "name" $c._name) | nindent 4 }}
spec:
  {{- if not $c.hpa.enabled }}
  replicas: {{ int $c.replicas }}
  {{- end }}
  revisionHistoryLimit: {{ int $c.revisionHistoryLimit }}
  strategy:
    {{- toYaml $strategy | nindent 4 }}
  selector:
    matchLabels:
      {{- include "papita.selectorLabels" (dict "root" $root "name" $c._name) | nindent 6 }}
  template:
    metadata:
      labels:
        {{- include "papita.labels" (dict "root" $root "name" $c._name) | nindent 8 }}
        {{- with $c.podLabels }}
        {{- toYaml . | nindent 8 }}
        {{- end }}
      annotations:
        {{- include "papita.podAnnotations" (dict "c" $c "v" $v) | nindent 8 }}
    spec:
      {{- include "papita.podSpec" (dict "root" $root "v" $v "c" $c) | trim | nindent 6 }}
{{- end }}
{{- end -}}

{{/*
CronJob for a component with kind=cronjob (requires schedule).
Call with: (dict "root" $ "name" "nightly" ["component" .Values.components.nightly]).
*/}}
{{- define "papita.cronjob" -}}
{{- $r := include "papita.resolve" . | fromJson -}}
{{- $root := .root -}}
{{- $v := $r.v -}}
{{- $c := $r.c -}}
{{- if and $c.enabled (eq (toString $c.kind) "cronjob") }}
{{- if not $c.schedule -}}
{{- fail (printf "papita: %s.schedule is required for kind=cronjob" $c._path) -}}
{{- end }}
---
apiVersion: batch/v1
kind: CronJob
metadata:
  name: {{ $c._full }}
  labels:
    {{- include "papita.labels" (dict "root" $root "name" $c._name) | nindent 4 }}
spec:
  schedule: {{ $c.schedule | quote }}
  {{- with $c.timeZone }}
  timeZone: {{ . | quote }}
  {{- end }}
  suspend: {{ $c.suspend }}
  concurrencyPolicy: {{ $c.concurrencyPolicy }}
  startingDeadlineSeconds: {{ int $c.startingDeadlineSeconds }}
  successfulJobsHistoryLimit: {{ int $c.successfulJobsHistoryLimit }}
  failedJobsHistoryLimit: {{ int $c.failedJobsHistoryLimit }}
  jobTemplate:
    metadata:
      labels:
        {{- include "papita.labels" (dict "root" $root "name" $c._name) | nindent 8 }}
    spec:
      backoffLimit: {{ int $c.backoffLimit }}
      activeDeadlineSeconds: {{ int $c.activeDeadlineSeconds }}
      ttlSecondsAfterFinished: {{ int $c.ttlSecondsAfterFinished }}
      template:
        metadata:
          labels:
            {{- include "papita.labels" (dict "root" $root "name" $c._name) | nindent 12 }}
            {{- with $c.podLabels }}
            {{- toYaml . | nindent 12 }}
            {{- end }}
          annotations:
            {{- include "papita.podAnnotations" (dict "c" $c "v" $v) | nindent 12 }}
        spec:
          {{- include "papita.podSpec" (dict "root" $root "v" $v "c" $c "restartPolicy" "Never") | trim | nindent 10 }}
{{- end }}
{{- end -}}

{{/*
Job from jobs.<name>, typically a migration run as a Helm pre-install/pre-upgrade hook
(hooks.style=helm, which Argo CD maps to PreSync) or a native Argo CD PreSync/PostSync hook
(hooks.style=argocd). `component: api` inherits image, args, env, config, secrets, resources,
security overrides and NetworkPolicy egress from that component.
Call with: (dict "root" $ "name" "migrate" ["job" .Values.jobs.migrate]).
*/}}
{{- define "papita.job" -}}
{{- if not (hasKey . "job") -}}
{{- $_ := set . "job" (index (.root.Values.jobs | default dict) .name | default dict) -}}
{{- end -}}
{{- $r := include "papita.resolve" . | fromJson -}}
{{- $root := .root -}}
{{- $v := $r.v -}}
{{- $c := $r.c -}}
{{- if $c.enabled }}
{{- $hooks := include "papita.hookAnnotations" (dict "v" $v "c" $c) }}
---
apiVersion: batch/v1
kind: Job
metadata:
  name: {{ $c._full }}
  labels:
    {{- include "papita.labels" (dict "root" $root "name" $c._name) | nindent 4 }}
  {{- with $hooks }}
  annotations:
    {{- . | nindent 4 }}
  {{- end }}
spec:
  backoffLimit: {{ int $c.backoffLimit }}
  activeDeadlineSeconds: {{ int $c.activeDeadlineSeconds }}
  ttlSecondsAfterFinished: {{ int $c.ttlSecondsAfterFinished }}
  template:
    metadata:
      labels:
        {{- include "papita.labels" (dict "root" $root "name" $c._name) | nindent 8 }}
        {{- with $c.podLabels }}
        {{- toYaml . | nindent 8 }}
        {{- end }}
      annotations:
        {{- include "papita.podAnnotations" (dict "c" $c "v" $v) | nindent 8 }}
    spec:
      {{- include "papita.podSpec" (dict "root" $root "v" $v "c" $c "restartPolicy" "Never") | trim | nindent 6 }}
{{- end }}
{{- end -}}
