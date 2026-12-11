{{/*
One External Secrets Operator v1 ExternalSecret.
externalSecrets.secrets.<name>:
  existingSecret  use this pre-created Secret instead (no ExternalSecret is rendered)
  targetName      Kubernetes Secret name (default: <name>)
  remoteKey       dataFrom.extract key, e.g. /<org>/<cluster>/<app>/<env>/<purpose>
  data            {ENV_NAME: "<remote key>" | {key, property, version}} -> spec.data remoteRef entries
  template        spec.target.template (optional)
  store           per-secret {name, kind} override of externalSecrets.store
The store name has no default: externalSecrets.store.name must be set.
Call with: (dict "root" $ "name" "app-runtime" "secret" $cfg ["v" $values]).
*/}}
{{- define "papita.externalsecret" -}}
{{- $root := .root -}}
{{- $v := .v -}}
{{- if not $v -}}
{{- $v = include "papita.values" $root | fromJson -}}
{{- end -}}
{{- $es := $v.externalSecrets -}}
{{- $s := .secret | default dict -}}
{{- $name := .name -}}
{{- if and $es.enabled (ne (toString $s.enabled) "false") (not $s.existingSecret) }}
{{- $store := deepCopy $es.store -}}
{{- $_ := include "papita.util.merge" (dict "dst" $store "src" ($s.store | default dict)) -}}
{{- if not $store.name -}}
{{- fail (printf "papita: externalSecrets.store.name is required for externalSecrets.secrets.%s (the ClusterSecretStore name; there is no default), or set existingSecret" $name) -}}
{{- end -}}
{{- if not (or $s.remoteKey $s.data) -}}
{{- fail (printf "papita: externalSecrets.secrets.%s needs remoteKey or data (or existingSecret)" $name) -}}
{{- end -}}
{{- $target := $s.targetName | default $name -}}
{{- $data := list -}}
{{- range $k := keys ($s.data | default dict) | sortAlpha -}}
{{- $ref := index $s.data $k -}}
{{- if kindIs "map" $ref -}}
{{- $data = append $data (dict "secretKey" $k "remoteRef" $ref) -}}
{{- else -}}
{{- $data = append $data (dict "secretKey" $k "remoteRef" (dict "key" (toString $ref))) -}}
{{- end -}}
{{- end -}}
{{- $style := toString $v.hooks.style }}
---
apiVersion: external-secrets.io/v1
kind: ExternalSecret
metadata:
  name: {{ $target }}
  labels:
    {{- include "papita.labels" (dict "root" $root) | nindent 4 }}
  {{- if $es.asHook }}
  annotations:
    {{- if eq $style "argocd" }}
    argocd.argoproj.io/hook: PreSync
    argocd.argoproj.io/hook-delete-policy: BeforeHookCreation
    argocd.argoproj.io/sync-wave: "-10"
    {{- else }}
    helm.sh/hook: pre-install,pre-upgrade
    helm.sh/hook-weight: "-10"
    helm.sh/hook-delete-policy: before-hook-creation
    {{- end }}
  {{- end }}
spec:
  refreshInterval: {{ $s.refreshInterval | default $es.refreshInterval }}
  secretStoreRef:
    name: {{ $store.name }}
    kind: {{ $store.kind | default "ClusterSecretStore" }}
  target:
    name: {{ $target }}
    {{- /* As a hook the ExternalSecret is recreated on every sync; Orphan keeps the Secret meanwhile. */}}
    creationPolicy: {{ $s.creationPolicy | default (ternary "Orphan" "Owner" (eq (toString $es.asHook) "true")) }}
    {{- with $s.deletionPolicy }}
    deletionPolicy: {{ . }}
    {{- end }}
    {{- with $s.template }}
    template:
      {{- toYaml . | nindent 6 }}
    {{- end }}
  {{- with $s.remoteKey }}
  dataFrom:
    - extract:
        key: {{ . }}
  {{- end }}
  {{- with $data }}
  data:
    {{- toYaml . | nindent 4 }}
  {{- end }}
{{- end }}
{{- end -}}

{{/* Every ExternalSecret in externalSecrets.secrets. Call with the root context. */}}
{{- define "papita.externalsecrets" -}}
{{- $root := . -}}
{{- $v := include "papita.values" $root | fromJson -}}
{{- range $name := keys ($v.externalSecrets.secrets | default dict) | sortAlpha -}}
{{- include "papita.externalsecret" (dict "root" $root "v" $v "name" $name "secret" (index $v.externalSecrets.secrets $name)) -}}
{{- end -}}
{{- end -}}
