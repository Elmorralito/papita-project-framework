{{/*
Release-wide validation, run by "papita.all" before anything renders:
  - environment must be one of "papita.environments" (case-insensitive), so a typo cannot skip the
    production gate;
  - global security.* weakenings fail (opt-outs are per component only);
  - component/job names must be DNS labels, unique across components and jobs, and not reserved;
  - kind must be deployment or cronjob;
  - names, label keys/values, class names, enums and quantities written into manifests must match
    their Kubernetes format ("papita.validate.format"), also when the app chart has no schema;
  - a pre hook Job needs hookWeight > -10, and every secret it loads must be pre-created
    (existingSecret) or come from a hook ExternalSecret (asHook), otherwise a fresh install deadlocks;
  - in production (environment=prod|production) every opt-out listed by "papita.optOuts" (per-component
    security weakenings, token volumes, probe/lifecycle hosts, allow-all extra NetworkPolicy rules,
    Service types other than ClusterIP, networkPolicy.enabled=false, world-wide CIDRs, an ingress
    without allowedSourceRanges, a public route without origin verify, unrestricted metrics proxy
    RBAC, access.rbac.allow*) fails unless security.allowInsecure=true (then NOTES lists them).
Call with the root context. Renders nothing.
*/}}
{{- define "papita.validate" -}}
{{- $root := . -}}
{{- $v := include "papita.values" $root | fromJson -}}
{{- $envs := include "papita.environments" $root | fromJsonArray -}}
{{- if not (has (lower (toString $v.environment)) $envs) -}}
{{- fail (printf "papita: environment=%q is not recognised (use one of %s); only prod and production turn on the production gate, so a misspelt production environment would skip it" (toString $v.environment) (join ", " $envs)) -}}
{{- end -}}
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
{{- range $key, $format := dict "nameOverride" "dnsLabel" "fullnameOverride" "dnsLabel" "app.partOf" "labelValue" "app.clientId" "labelValue" "app.clientLabelKey" "labelKey" "persistence.storageClass" "dnsSubdomain" "ingress.className" "dnsSubdomain" "metricsScrape.scraperServiceAccount.name" "dnsSubdomain" "metricsScrape.scraperServiceAccount.namespace" "dnsLabel" -}}
{{- $val := $v -}}
{{- range $part := splitList "." $key -}}
{{- $val = index ($val | default dict) $part -}}
{{- end -}}
{{- include "papita.validate.format" (dict "path" $key "value" $val "format" $format) -}}
{{- end -}}
{{- include "papita.validate.enum" (dict "path" "image.pullPolicy" "value" $v.image.pullPolicy "allowed" (list "Always" "IfNotPresent" "Never")) -}}
{{- range $name := keys $v.components | sortAlpha -}}
{{- $c := include "papita.effective" (dict "root" $root "v" $v "name" $name "component" (index $v.components $name)) | fromJson -}}
{{- if $c.enabled -}}
{{- include "papita.validate.componentFormats" (dict "c" $c) -}}
{{- end -}}
{{- end -}}
{{- range $name := keys $v.jobs | sortAlpha -}}
{{- $j := include "papita.effective" (dict "root" $root "v" $v "name" $name "job" (index $v.jobs $name)) | fromJson -}}
{{- if $j.enabled -}}
{{- include "papita.validate.componentFormats" (dict "c" $j) -}}
{{- end -}}
{{- if and $j.enabled (eq (toString $j.hook) "pre") -}}
{{- if le (int $j.hookWeight) -10 -}}
{{- fail (printf "papita: %s.hookWeight must be greater than -10 so the hook ExternalSecrets and the Job's NetworkPolicy (weight -10) exist before the Job" $j._path) -}}
{{- end -}}
{{- range $s := $j.envFromSecrets | default list -}}
{{- $_ := include "papita.secretName" (dict "root" $root "v" $v "name" $s "path" $j._path) -}}
{{- if eq (include "papita.externalSecretMode" (dict "v" $v "name" $s)) "regular" -}}
{{- fail (printf "papita: %s is a pre-install/PreSync hook but its secret %q comes from an ExternalSecret that is not a hook, so a fresh install would wait for a Secret created only after the hooks; set externalSecrets.secrets.%s.asHook=true (or externalSecrets.asHook=true), or use existingSecret" $j._path $s $s) -}}
{{- end -}}
{{- end -}}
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
{{- if eq (toString $v.publicRoute.enabled) "true" }}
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
