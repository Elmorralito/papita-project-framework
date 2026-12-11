{{/*
Release-wide validation, run by "papita.all" before anything renders:
  - global security.* weakenings fail (opt-outs are per component only);
  - component/job names must be DNS labels, unique across components and jobs, and not reserved;
  - kind must be deployment or cronjob;
  - in production (environment=prod|production) every per-component opt-out, and
    networkPolicy.enabled=false, fail unless security.allowInsecure=true (then NOTES lists them).
Call with the root context. Renders nothing.
*/}}
{{- define "papita.validate" -}}
{{- $root := . -}}
{{- $v := include "papita.values" $root | fromJson -}}
{{- include "papita.security.validateGlobal" $v -}}
{{- $reserved := concat (include "papita.networkpolicy.reserved" $root | fromJsonArray) (list "default-deny") -}}
{{- range $name := concat (keys $v.components) (keys $v.jobs) -}}
{{- if not (regexMatch "^[a-z]([-a-z0-9]*[a-z0-9])?$" $name) -}}
{{- fail (printf "papita: component/job name %q must be a lowercase DNS label" $name) -}}
{{- end -}}
{{- if has $name $reserved -}}
{{- fail (printf "papita: component/job name %q is reserved (%s)" $name (join ", " $reserved)) -}}
{{- end -}}
{{- if and (hasKey $v.components $name) (hasKey $v.jobs $name) -}}
{{- fail (printf "papita: %q is both a component and a job; names must be unique" $name) -}}
{{- end -}}
{{- end -}}
{{- range $name := keys $v.components -}}
{{- $kind := toString (dig "kind" "deployment" (index $v.components $name | default dict)) -}}
{{- if not (has $kind (list "deployment" "cronjob")) -}}
{{- fail (printf "papita: components.%s.kind must be deployment or cronjob, got %q" $name $kind) -}}
{{- end -}}
{{- end -}}
{{- if and (include "papita.isProd" $v) (ne (toString $v.security.allowInsecure) "true") -}}
{{- $optOuts := include "papita.optOuts" $root | fromJsonArray -}}
{{- if $optOuts -}}
{{- fail (printf "papita: production render with security opt-outs (%s); remove them or set security.allowInsecure=true and announce it" (join ", " $optOuts)) -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/*
Every object of one component: ServiceAccount, ConfigMap, PVC, Deployment or CronJob, Service,
HPA, PDB and NetworkPolicy.
Call with: (dict "root" $ "name" "api" ["component" .Values.components.api] ["v" $values]).
*/}}
{{- define "papita.component" -}}
{{- $args := dict "root" .root "name" .name "v" .v -}}
{{- if hasKey . "component" -}}
{{- $_ := set $args "component" .component -}}
{{- end -}}
{{- if not $args.v -}}
{{- $_ := set $args "v" (include "papita.values" .root | fromJson) -}}
{{- end -}}
{{- range $t := list "papita.serviceaccount" "papita.configmap" "papita.pvc" "papita.deployment" "papita.cronjob" "papita.service" "papita.hpa" "papita.pdb" "papita.networkpolicy" -}}
{{- include $t $args -}}
{{- end -}}
{{- end -}}

{{/*
The whole release: validation, the default-deny NetworkPolicy, ExternalSecrets, every component,
every job (with its NetworkPolicy), ingress, public HTTPRoute, metrics RBAC and access RBAC.
Call with the root context: {{ include "papita.all" . }}
*/}}
{{- define "papita.all" -}}
{{- $root := . -}}
{{- include "papita.validate" $root -}}
{{- $v := include "papita.values" $root | fromJson -}}
{{- include "papita.networkpolicy.defaultDeny" $root -}}
{{- include "papita.externalsecrets" $root -}}
{{- range $name := keys $v.components | sortAlpha -}}
{{- include "papita.component" (dict "root" $root "v" $v "name" $name "component" (index $v.components $name)) -}}
{{- end -}}
{{- range $name := keys $v.jobs | sortAlpha -}}
{{- include "papita.job" (dict "root" $root "v" $v "name" $name "job" (index $v.jobs $name)) -}}
{{- include "papita.networkpolicy" (dict "root" $root "v" $v "name" $name "job" (index $v.jobs $name)) -}}
{{- end -}}
{{- include "papita.ingress" $root -}}
{{- include "papita.httproute" $root -}}
{{- include "papita.metricsRbac" $root -}}
{{- include "papita.accessRbac" $root -}}
{{- end -}}

{{/* Alias of "papita.all". */}}
{{- define "papita.app" -}}
{{- include "papita.all" . -}}
{{- end -}}

{{/*
Text for the app chart's NOTES.txt: announced opt-outs, enforcement caveats and routing hints.
Use in templates/NOTES.txt: {{ include "papita.notes" . }}
*/}}
{{- define "papita.notes" -}}
{{- $root := . -}}
{{- $v := include "papita.values" $root | fromJson -}}
{{- $optOuts := include "papita.optOuts" $root | fromJsonArray -}}
{{- $ns := $root.Release.Namespace -}}
Release {{ $root.Release.Name }} in namespace {{ $ns }} (environment={{ $v.environment }}), rendered by papita-app-lib.
{{- if $optOuts }}

WARNING: explicit security opt-outs in this release{{ if include "papita.isProd" $v }} (allowed by security.allowInsecure=true){{ end }}:
{{- range $optOuts }}
  - {{ . }}
{{- end }}
{{- else }}

Hardened defaults are in effect for every pod (no opt-outs).
{{- end }}
{{- if $v.networkPolicy.enabled }}

NetworkPolicy: default-deny ingress and egress plus per-component allows. Some CNIs (for example
plain flannel) do not enforce NetworkPolicy; verify isolation with a probe pod.
{{- end }}
{{- if $v.publicRoute.enabled }}
{{- $ov := include "papita.originVerify" $root | fromJson }}
{{- if and $ov.configured (not $ov.resolved) }}

WARNING: publicRoute is enabled but Secret {{ $v.publicRoute.originVerify.existingSecret }} (key
{{ $v.publicRoute.originVerify.key }}) could not be read, so the HTTPRoute was NOT rendered (fail closed).
{{- else if not $ov.configured }}

WARNING: publicRoute is rendered without an origin-verify header match (originVerify.required=false).
{{- end }}
{{- end }}
{{- if $v.metricsScrape.enabled }}
{{- $sa := $v.metricsScrape.scraperServiceAccount | default dict }}
{{- if $sa.name }}

Metrics: scrape through the API service proxy as {{ $sa.namespace }}/{{ $sa.name }}:
  /api/v1/namespaces/{{ $ns }}/services/<service>:<metrics-port>/proxy<metrics-path>
{{- else }}

Metrics: metricsScrape.scraperServiceAccount.name is empty, so no services/proxy Role is rendered.
{{- end }}
{{- end }}
{{- end -}}
