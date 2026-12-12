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

{{/*
Fail unless .value is unset/empty or a scalar in the named format, so a value written into a
manifest can never carry a newline or YAML syntax, even when the app chart has no values schema.
Formats: dnsLabel, dnsSubdomain, labelValue, labelKey (optional DNS prefix + "/"), quantity.
Lengths are left to the API server (names are truncated by the helpers anyway).
Call with: (dict "path" "ingress.className" "value" $value "format" "dnsSubdomain"). Renders nothing.
*/}}
{{- define "papita.validate.format" -}}
{{- $label := `[a-z0-9]([-a-z0-9]*[a-z0-9])?` -}}
{{- $formats := dict
  "dnsLabel" (list (printf "^%s$" $label) "a DNS-1123 label")
  "dnsSubdomain" (list (printf "^%s(\\.%s)*$" $label $label) "a DNS-1123 subdomain")
  "labelValue" (list `^[A-Za-z0-9]([-A-Za-z0-9_.]*[A-Za-z0-9])?$` "a label value")
  "labelKey" (list (printf "^(%s(\\.%s)*/)?[A-Za-z0-9]([-A-Za-z0-9_.]*[A-Za-z0-9])?$" $label $label) "a qualified label key")
  "quantity" (list `^[+]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([KMGTPE]i|[numkMGTPE]|[eE][+-]?[0-9]+)?$` "a resource quantity") -}}
{{- $f := index $formats .format -}}
{{- if not $f -}}
{{- fail (printf "papita: internal error: unknown format %q" .format) -}}
{{- end -}}
{{- if or (kindIs "map" .value) (kindIs "slice" .value) -}}
{{- fail (printf "papita: %s must be %s, not a %s" .path (index $f 1) (kindOf .value)) -}}
{{- end -}}
{{- if not (kindIs "invalid" .value) -}}
{{- $s := toString .value -}}
{{- if eq .format "quantity" -}}
{{- $s = include "papita.util.quantity" .value -}}
{{- end -}}
{{- if and $s (not (regexMatch (index $f 0) $s)) -}}
{{- fail (printf "papita: %s=%q is not %s" .path $s (index $f 1)) -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/*
A quantity value as a string. Values pass through JSON, so integers arrive as float64 and toString
would print large ones in exponent form (1.073741824e+09); whole numbers are printed as integers.
Call with the value. Renders the string.
*/}}
{{- define "papita.util.quantity" -}}
{{- if and (kindIs "float64" .) (eq (float64 (int64 .)) .) -}}
{{- printf "%d" (int64 .) -}}
{{- else -}}
{{- toString . -}}
{{- end -}}
{{- end -}}

{{/*
Fail unless .value is unset/empty or one of .allowed.
Call with: (dict "path" "image.pullPolicy" "value" $value "allowed" (list "Always" "IfNotPresent" "Never")).
*/}}
{{- define "papita.validate.enum" -}}
{{- if not (kindIs "invalid" .value) -}}
{{- $s := toString .value -}}
{{- if and $s (not (has $s .allowed)) -}}
{{- fail (printf "papita: %s=%q must be one of %s" .path $s (join ", " .allowed)) -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/* Effective release values (defaults + .Values) as JSON. Call with the root context. */}}
{{- define "papita.values" -}}
{{- $d := include "papita.defaults" . | fromYaml -}}
{{- $_ := include "papita.util.merge" (dict "dst" $d "src" (deepCopy .Values)) -}}
{{- toJson $d -}}
{{- end -}}

{{/* Recognised environment values as a JSON list ("papita.validate" fails on anything else). */}}
{{- define "papita.environments" -}}
{{- toJson (list "local" "dev" "ci" "test" "staging" "preprod" "prod" "production") -}}
{{- end -}}

{{/* "true" when the environment is production. Call with effective values. */}}
{{- define "papita.isProd" -}}
{{- if has (lower (toString .environment)) (list "prod" "production") -}}true{{- end -}}
{{- end -}}

{{/*
Effective component or job as JSON: defaults, then (for jobs) the inherited component and the
job defaults, then the raw values, then (for jobs) the forced job keys (a job that sets port,
service, replicas, probes, metrics, hpa, pdb, persistence, serviceAccount, schedule, kind or
networkPolicy.ingressFrom fails), plus derived keys: _name, _path, _full, _job, _pod, _container,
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
{{- $_ := include "papita.util.merge" (dict "dst" $c "src" (include "papita.defaults.job" $root | fromYaml)) -}}
{{- range $key := list "port" "replicas" "service" "probes" "metrics" "hpa" "pdb" "persistence" "serviceAccount" "schedule" "kind" -}}
{{- if and (hasKey $raw $key) (not (kindIs "invalid" (index $raw $key))) -}}
{{- fail (printf "papita: jobs.%s.%s is not allowed; jobs never expose ports, scale, get probes, persist or get a ServiceAccount of their own" $name $key) -}}
{{- end -}}
{{- end -}}
{{- if and (kindIs "map" $raw.networkPolicy) (hasKey $raw.networkPolicy "ingressFrom") (not (kindIs "invalid" (index $raw.networkPolicy "ingressFrom"))) -}}
{{- fail (printf "papita: jobs.%s.networkPolicy.ingressFrom is not allowed; jobs accept no ingress" $name) -}}
{{- end -}}
{{- end -}}
{{- $_ := include "papita.util.merge" (dict "dst" $c "src" (deepCopy $raw)) -}}
{{- if $isJob -}}
{{- /* Applied after the raw values so they always win: jobs never expose ports, scale, persist, or reuse the component ServiceAccount (it may not exist yet during pre-install hooks). */ -}}
{{- $_ := set $c "kind" "job" -}}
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
