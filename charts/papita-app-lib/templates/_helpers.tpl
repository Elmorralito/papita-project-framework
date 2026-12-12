{{/* Chart name, overridable with nameOverride. Call with the root context. */}}
{{- define "papita.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Release-scoped name prefix, 63-char safe. Call with the root context. */}}
{{- define "papita.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/*
<fullname>-<component>, 63-char safe: the prefix is truncated so the component suffix survives.
Call with: (dict "root" $ "name" "api").
*/}}
{{- define "papita.componentFullname" -}}
{{- $suffix := printf "-%s" .name -}}
{{- $prefix := include "papita.fullname" .root | trunc (int (sub 63 (len $suffix))) | trimSuffix "-" -}}
{{- printf "%s%s" $prefix $suffix -}}
{{- end -}}

{{- define "papita.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/*
Selector labels. Call with: (dict "root" $ ["name" "api"]).
Without a name the selector matches every pod of the release.
*/}}
{{- define "papita.selectorLabels" -}}
app.kubernetes.io/name: {{ include "papita.name" .root | quote }}
app.kubernetes.io/instance: {{ .root.Release.Name | quote }}
{{- with .name }}
app.kubernetes.io/component: {{ . | quote }}
{{- end }}
{{- end -}}

{{/*
Common labels: app.kubernetes.io/*, part-of and the client label (<app.clientLabelKey>: <app.clientId>).
Call with: (dict "root" $ ["name" "api"]).
*/}}
{{- define "papita.labels" -}}
{{- $root := .root -}}
{{- $app := $root.Values.app | default dict -}}
helm.sh/chart: {{ include "papita.chart" $root | quote }}
{{ include "papita.selectorLabels" . }}
{{- with $root.Chart.AppVersion }}
app.kubernetes.io/version: {{ . | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ $root.Release.Service | quote }}
app.kubernetes.io/part-of: {{ $app.partOf | default (include "papita.name" $root) | quote }}
{{- with $app.clientId }}
{{ $app.clientLabelKey | default "papita.io/client" | quote }}: {{ . | quote }}
{{- end }}
{{- end -}}

{{/*
Image reference. Requires a digest (preferred) or an explicit tag; fails on an empty tag or "latest".
repository = image.repository, or <registry>/<owner>/<name> with registry/owner falling back to the global image.*.
Call with: (dict "v" $values "c" $component).
*/}}
{{- define "papita.image" -}}
{{- $g := .v.image | default dict -}}
{{- $c := .c -}}
{{- $img := $c.image | default dict -}}
{{- $repo := $img.repository | default "" -}}
{{- if not $repo -}}
{{- if not $img.name -}}
{{- fail (printf "papita: %s.image.name (or image.repository) is required" $c._path) -}}
{{- end -}}
{{- $parts := list -}}
{{- range (list ($img.registry | default $g.registry) ($img.owner | default $g.owner) $img.name) -}}
{{- if . -}}
{{- $parts = append $parts . -}}
{{- end -}}
{{- end -}}
{{- $repo = join "/" $parts -}}
{{- end -}}
{{- $tag := toString ($img.tag | default ($g.tag | default "")) -}}
{{- $digest := toString ($img.digest | default "") -}}
{{- if eq (lower $tag) "latest" -}}
{{- fail (printf "papita: %s.image.tag is \"latest\"; pin image.digest (preferred) or an immutable tag" $c._path) -}}
{{- end -}}
{{- if $digest -}}
{{- if not (regexMatch "^sha256:[a-f0-9]{64}$" $digest) -}}
{{- fail (printf "papita: %s.image.digest must look like sha256:<64 hex chars>" $c._path) -}}
{{- end -}}
{{- if $tag -}}
{{- printf "%s:%s@%s" $repo $tag $digest -}}
{{- else -}}
{{- printf "%s@%s" $repo $digest -}}
{{- end -}}
{{- else if $tag -}}
{{- printf "%s:%s" $repo $tag -}}
{{- else -}}
{{- fail (printf "papita: %s.image has no digest or tag; set image.digest (preferred) or image.tag (empty and \"latest\" are rejected)" $c._path) -}}
{{- end -}}
{{- end -}}

{{/*
Resolve a logical secret name (externalSecrets.secrets key) to the Kubernetes Secret name:
existingSecret, else targetName, else <fullname>-<name> (release-prefixed so releases never collide).
Fails on a name that is not declared in externalSecrets.secrets.
Call with: (dict "root" $ "v" $values "name" "app-runtime" ["path" "components.api"]).
*/}}
{{- define "papita.secretName" -}}
{{- $secrets := .v.externalSecrets.secrets | default dict -}}
{{- if not (hasKey $secrets .name) -}}
{{- fail (printf "papita: %senvFromSecrets entry %q is not declared in externalSecrets.secrets (declare it, with existingSecret for a pre-created Secret)" (ternary (printf "%s." (toString .path)) "" (not (empty .path))) .name) -}}
{{- end -}}
{{- $s := index $secrets .name | default dict -}}
{{- $s.existingSecret | default ($s.targetName | default (include "papita.componentFullname" (dict "root" .root "name" .name))) -}}
{{- end -}}

{{/*
Pod annotations: default container, checksum/config (config + env), checksum/secrets (the
externalSecrets definitions behind envFromSecrets, so a remoteKey/data change rolls the pods),
then podAnnotations. Call with: (dict "c" $component ["v" $values]).
*/}}
{{- define "papita.podAnnotations" -}}
{{- $c := .c -}}
{{- $a := dict "kubectl.kubernetes.io/default-container" $c._name -}}
{{- $_ := set $a "checksum/config" (toJson (dict "config" $c.config "env" $c.env) | sha256sum) -}}
{{- if and .v $c.envFromSecrets -}}
{{- $defs := dict -}}
{{- range $c.envFromSecrets -}}
{{- $_ := set $defs . (index ($.v.externalSecrets.secrets | default dict) . | default dict) -}}
{{- end -}}
{{- $_ := set $a "checksum/secrets" (toJson $defs | sha256sum) -}}
{{- end -}}
{{- $_ := include "papita.util.merge" (dict "dst" $a "src" ($c.podAnnotations | default dict)) -}}
{{- toYaml $a -}}
{{- end -}}

{{/*
Hook annotations for jobs (hook: pre | post) in Helm or Argo CD style. There is no "none": a Job
outside the sync hooks has an immutable pod template, so upgrades that change it fail.
Call with: (dict "v" $values "c" $job).
*/}}
{{- define "papita.hookAnnotations" -}}
{{- $c := .c -}}
{{- $hook := toString $c.hook -}}
{{- if not (has $hook (list "pre" "post")) -}}
{{- fail (printf "papita: %s.hook must be pre or post (got %q); a Job outside the sync hooks cannot be upgraded because its pod template is immutable, so use a hook or a kind=cronjob component" $c._path $hook) -}}
{{- end -}}
{{- $style := toString .v.hooks.style -}}
{{- if not (has $style (list "helm" "argocd")) -}}
{{- fail "papita: hooks.style must be helm or argocd" -}}
{{- end -}}
{{- if eq $style "argocd" -}}
argocd.argoproj.io/hook: {{ ternary "PreSync" "PostSync" (eq $hook "pre") }}
argocd.argoproj.io/hook-delete-policy: BeforeHookCreation,HookSucceeded
argocd.argoproj.io/sync-wave: {{ int $c.hookWeight | quote }}
{{- else -}}
helm.sh/hook: {{ ternary "pre-install,pre-upgrade" "post-install,post-upgrade" (eq $hook "pre") }}
helm.sh/hook-weight: {{ int $c.hookWeight | quote }}
helm.sh/hook-delete-policy: before-hook-creation,hook-succeeded
{{- end -}}
{{- end -}}

{{/*
Pod template labels: common labels plus podLabels. podLabels may not set app.kubernetes.io/*, helm.sh/*
or the client label key, because those carry the selector and ownership.
Call with: (dict "root" $ "c" $component).
*/}}
{{- define "papita.podLabels" -}}
{{- $root := .root -}}
{{- $c := .c -}}
{{- $clientKey := ($root.Values.app | default dict).clientLabelKey | default "papita.io/client" -}}
{{- range $k := keys ($c.podLabels | default dict) | sortAlpha -}}
{{- if or (hasPrefix "app.kubernetes.io/" $k) (hasPrefix "helm.sh/" $k) (eq $k $clientKey) -}}
{{- fail (printf "papita: %s.podLabels.%s is reserved (app.kubernetes.io/*, helm.sh/* and %s carry the selector and ownership labels)" $c._path $k $clientKey) -}}
{{- end -}}
{{- end -}}
{{- include "papita.labels" (dict "root" $root "name" $c._name) }}
{{- with $c.podLabels }}
{{ toYaml . }}
{{- end }}
{{- end -}}
