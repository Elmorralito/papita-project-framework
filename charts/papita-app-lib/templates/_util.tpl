{{/*
Deep-merge .src into .dst in place. Maps merge recursively; every other value
(lists, false, 0, "") replaces the destination. Unlike sprig merge/mergeOverwrite,
an explicit false is never dropped.
Call with: (dict "dst" $dst "src" $src). Renders nothing.
*/}}
{{- define "papita.util.merge" -}}
{{- $dst := .dst -}}
{{- range $k, $sv := .src -}}
{{- $dv := index $dst $k -}}
{{- if and (kindIs "map" $sv) (kindIs "map" $dv) -}}
{{- include "papita.util.merge" (dict "dst" $dv "src" $sv) -}}
{{- else -}}
{{- $_ := set $dst $k $sv -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/* Effective release values (defaults + .Values) as JSON. Call with the root context. */}}
{{- define "papita.values" -}}
{{- $d := include "papita.defaults" . | fromYaml -}}
{{- $_ := include "papita.util.merge" (dict "dst" $d "src" (deepCopy .Values)) -}}
{{- toJson $d -}}
{{- end -}}

{{/* "true" when the environment is production. Call with effective values. */}}
{{- define "papita.isProd" -}}
{{- if has (lower (toString .environment)) (list "prod" "production") -}}true{{- end -}}
{{- end -}}

{{/*
Effective component or job as JSON: defaults, then (for jobs) the inherited component,
then the raw values, plus derived keys: _name, _path, _full, _job, _pod, _container,
_automount, _tmpSizeLimit.
Call with: (dict "root" $ "name" "api" ["component" $raw | "job" $raw] ["v" $values]).
Without "component"/"job" the name is looked up in components, then jobs.
*/}}
{{- define "papita.effective" -}}
{{- $root := .root -}}
{{- $v := .v -}}
{{- if not $v -}}
{{- $v = include "papita.values" $root | fromJson -}}
{{- end -}}
{{- $name := .name -}}
{{- $isJob := false -}}
{{- $raw := dict -}}
{{- if hasKey . "job" -}}
{{- $isJob = true -}}
{{- $raw = .job | default dict -}}
{{- else if hasKey . "component" -}}
{{- $raw = .component | default dict -}}
{{- else if hasKey $v.components $name -}}
{{- $raw = index $v.components $name | default dict -}}
{{- else if hasKey $v.jobs $name -}}
{{- $isJob = true -}}
{{- $raw = index $v.jobs $name | default dict -}}
{{- else -}}
{{- fail (printf "papita: %q is neither a component nor a job" $name) -}}
{{- end -}}
{{- $c := include "papita.defaults.component" $root | fromYaml -}}
{{- if $isJob -}}
{{- with $raw.component -}}
{{- if not (hasKey $v.components .) -}}
{{- fail (printf "papita: jobs.%s.component %q is not a component" $name .) -}}
{{- end -}}
{{- $_ := include "papita.util.merge" (dict "dst" $c "src" (deepCopy (index $v.components . | default dict))) -}}
{{- end -}}
{{- /* Jobs never expose ports, scale, persist, or reuse the component ServiceAccount (it may not exist yet during pre-install hooks). */ -}}
{{- $_ := set $c "port" 0 -}}
{{- $_ := set $c "replicas" 1 -}}
{{- $_ := set $c "service" (dict "type" "ClusterIP" "port" 0 "annotations" dict) -}}
{{- $_ := set $c "probes" (dict "enabled" false) -}}
{{- $_ := set $c "metrics" (dict "enabled" false "port" 0 "path" "") -}}
{{- $_ := set $c "hpa" (dict "enabled" false) -}}
{{- $_ := set $c "pdb" (dict "enabled" false) -}}
{{- $_ := set $c "persistence" (dict "enabled" false) -}}
{{- $_ := set $c "serviceAccount" (dict "create" false "name" "" "annotations" dict) -}}
{{- $_ := set $c "schedule" "" -}}
{{- $np := deepCopy ($c.networkPolicy | default dict) -}}
{{- $_ := set $np "ingressFrom" list -}}
{{- $_ := set $c "networkPolicy" $np -}}
{{- $_ := include "papita.util.merge" (dict "dst" $c "src" (include "papita.defaults.job" $root | fromYaml)) -}}
{{- end -}}
{{- $_ := include "papita.util.merge" (dict "dst" $c "src" (deepCopy $raw)) -}}
{{- if $isJob -}}
{{- $_ := set $c "kind" "job" -}}
{{- end -}}
{{- $pod := deepCopy $v.security.podSecurityContext -}}
{{- $_ := include "papita.util.merge" (dict "dst" $pod "src" ($c.podSecurityContext | default dict)) -}}
{{- $ctr := deepCopy $v.security.containerSecurityContext -}}
{{- $_ := include "papita.util.merge" (dict "dst" $ctr "src" ($c.securityContext | default dict)) -}}
{{- $automount := $v.security.automountServiceAccountToken -}}
{{- if hasKey $c "automountServiceAccountToken" -}}
{{- $automount = $c.automountServiceAccountToken -}}
{{- end -}}
{{- $_ := set $c "_name" $name -}}
{{- $_ := set $c "_path" (printf "%s.%s" (ternary "jobs" "components" $isJob) $name) -}}
{{- $_ := set $c "_full" (include "papita.componentFullname" (dict "root" $root "name" $name)) -}}
{{- $_ := set $c "_job" $isJob -}}
{{- $_ := set $c "_pod" $pod -}}
{{- $_ := set $c "_container" $ctr -}}
{{- $_ := set $c "_automount" $automount -}}
{{- $_ := set $c "_tmpSizeLimit" ($c.tmpSizeLimit | default $v.security.tmpSizeLimit) -}}
{{- toJson $c -}}
{{- end -}}

{{/*
Resolve the arguments of a per-component template into (dict "v" $values "c" $component).
Accepts the same dict as "papita.effective".
*/}}
{{- define "papita.resolve" -}}
{{- if not .v -}}
{{- $_ := set . "v" (include "papita.values" .root | fromJson) -}}
{{- end -}}
{{- toJson (dict "v" .v "c" (include "papita.effective" . | fromJson)) -}}
{{- end -}}
