{{/*
Resolve route paths ([{path, component, pathType}], defaulting to "/" -> <defaultComponent>) into
backend descriptors, refusing /metrics and components whose metrics share the app port.
Call with: (dict "root" $ "v" $values "paths" $paths "component" $default "kind" "ingress"). Returns JSON.
*/}}
{{- define "papita.routePaths" -}}
{{- $root := .root -}}
{{- $v := .v -}}
{{- $paths := .paths | default (list (dict "path" "/" "component" .component)) -}}
{{- $out := list -}}
{{- range $p := $paths -}}
{{- $path := toString ($p.path | default "/") -}}
{{- $cname := $p.component | default $.component -}}
{{- if hasPrefix "/metrics" $path -}}
{{- fail (printf "papita: %s path %q is not allowed; /metrics is only reachable through the API service proxy" $.kind $path) -}}
{{- end -}}
{{- if not (hasKey $v.components $cname) -}}
{{- fail (printf "papita: %s path %q targets unknown component %q" $.kind $path $cname) -}}
{{- end -}}
{{- $c := include "papita.effective" (dict "root" $root "v" $v "name" $cname "component" (index $v.components $cname)) | fromJson -}}
{{- if not (and $c.enabled $c.port) -}}
{{- fail (printf "papita: %s path %q targets component %q, which is disabled or has no port" $.kind $path $cname) -}}
{{- end -}}
{{- if and $c.metrics.enabled (eq (int $c.metrics.port) (int $c.port)) -}}
{{- fail (printf "papita: components.%s is exposed by %s, so metrics.port must differ from port" $cname $.kind) -}}
{{- end -}}
{{- $out = append $out (dict "path" $path "pathType" ($p.pathType | default "") "service" $c._full "port" (int ($c.service.port | default $c.port))) -}}
{{- end -}}
{{- toJson $out -}}
{{- end -}}

{{/*
Private ingress (ingress-nginx by default). ingress.paths routes to components' "http" port;
allowedSourceRanges becomes the ingress-nginx source allowlist annotation, so it requires
className nginx (other controllers would silently ignore it). An empty list is an opt-out
("papita.optOuts"). Call with the root context.
*/}}
{{- define "papita.ingress" -}}
{{- $root := . -}}
{{- $v := include "papita.values" $root | fromJson -}}
{{- $ing := $v.ingress -}}
{{- if eq (toString $ing.enabled) "true" }}
{{- if and $ing.allowedSourceRanges (ne (toString $ing.className) "nginx") -}}
{{- fail (printf "papita: ingress.allowedSourceRanges is enforced through an ingress-nginx annotation and would be ignored by ingress.className %q; use className nginx, or clear the ranges and restrict access at your controller (an empty list is a security opt-out)" (toString $ing.className)) -}}
{{- end -}}
{{- $annotations := deepCopy ($ing.annotations | default dict) -}}
{{- if $ing.allowedSourceRanges -}}
{{- $_ := set $annotations "nginx.ingress.kubernetes.io/whitelist-source-range" (join "," $ing.allowedSourceRanges) -}}
{{- end -}}
{{- $paths := list -}}
{{- range (include "papita.routePaths" (dict "root" $root "v" $v "paths" $ing.paths "component" $ing.component "kind" "ingress") | fromJsonArray) -}}
{{- $paths = append $paths (dict "path" .path "pathType" (.pathType | default "Prefix") "backend" (dict "service" (dict "name" .service "port" (dict "name" "http")))) -}}
{{- end -}}
{{- $rule := dict "http" (dict "paths" $paths) -}}
{{- with $ing.host -}}
{{- $_ := set $rule "host" . -}}
{{- end }}
---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: {{ include "papita.fullname" $root | quote }}
  labels:
    {{- include "papita.labels" (dict "root" $root) | nindent 4 }}
  {{- with $annotations }}
  annotations:
    {{- toYaml . | nindent 4 }}
  {{- end }}
spec:
  {{- with $ing.className }}
  ingressClassName: {{ . | quote }}
  {{- end }}
  {{- with $ing.tls }}
  tls:
    {{- toYaml . | nindent 4 }}
  {{- end }}
  rules:
    {{- toYaml (list $rule) | nindent 4 }}
{{- end }}
{{- end -}}

{{/*
Origin-verify header value for the public route, as JSON {value, resolved, configured}.
publicRoute.originVerify.value (injected at apply time, never committed) wins; otherwise the key
originVerify.key of Secret originVerify.existingSecret is read with `lookup`, which only works
against a live cluster (helm install/upgrade); offline renders and Argo CD cannot resolve it.
Call with the root context.
*/}}
{{- define "papita.originVerify" -}}
{{- $v := include "papita.values" . | fromJson -}}
{{- $ov := $v.publicRoute.originVerify -}}
{{- $out := dict "value" "" "resolved" false "configured" false -}}
{{- if $ov.value -}}
{{- $out = dict "value" (toString $ov.value) "resolved" true "configured" true -}}
{{- else if $ov.existingSecret -}}
{{- $_ := set $out "configured" true -}}
{{- $secret := lookup "v1" "Secret" .Release.Namespace $ov.existingSecret | default dict -}}
{{- $enc := dig "data" ($ov.key | default "origin-verify") "" $secret -}}
{{- if $enc -}}
{{- $_ := set $out "value" (b64dec $enc) -}}
{{- $_ := set $out "resolved" true -}}
{{- end -}}
{{- end -}}
{{- toJson $out -}}
{{- end -}}

{{/*
Public Gateway API HTTPRoute attached to publicRoute.gateway (default Gateway "public" in
"envoy-gateway-system"). Every rule matches the origin-verify header when it is configured.
publicRoute.originVerify.required (default true) fails the render when nothing is configured;
required=false publishes the route without the header match, which is an opt-out ("papita.optOuts").
When a Secret is configured but cannot be resolved the route is not rendered at all (fail closed).
The target namespace must carry the label the Gateway admits (for example papita.io/public-routes: "true").
Call with the root context.
*/}}
{{- define "papita.httproute" -}}
{{- $root := . -}}
{{- $v := include "papita.values" $root | fromJson -}}
{{- $pr := $v.publicRoute -}}
{{- if eq (toString $pr.enabled) "true" -}}
{{- if not $pr.hostnames -}}
{{- fail "papita: publicRoute.enabled requires publicRoute.hostnames" -}}
{{- end -}}
{{- $ov := include "papita.originVerify" $root | fromJson -}}
{{- if and $pr.originVerify.required (not $ov.configured) -}}
{{- fail "papita: publicRoute.enabled requires publicRoute.originVerify.existingSecret or publicRoute.originVerify.value (injected at apply time, never committed); set publicRoute.originVerify.required=false to publish without the origin check" -}}
{{- end -}}
{{- if or (not $ov.configured) $ov.resolved }}
{{- $rules := list -}}
{{- range (include "papita.routePaths" (dict "root" $root "v" $v "paths" $pr.paths "component" $pr.component "kind" "publicRoute") | fromJsonArray) -}}
{{- $match := dict "path" (dict "type" (.pathType | default "PathPrefix") "value" .path) -}}
{{- if $ov.resolved -}}
{{- $_ := set $match "headers" (list (dict "type" "Exact" "name" $pr.originVerify.headerName "value" $ov.value)) -}}
{{- end -}}
{{- $rules = append $rules (dict "matches" (list $match) "backendRefs" (list (dict "name" .service "port" .port))) -}}
{{- end -}}
{{- $parent := dict "group" "gateway.networking.k8s.io" "kind" "Gateway" "name" $pr.gateway.name "namespace" $pr.gateway.namespace -}}
{{- with $pr.gateway.sectionName -}}
{{- $_ := set $parent "sectionName" . -}}
{{- end }}
---
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: {{ printf "%s-public" (include "papita.fullname" $root | trunc 56 | trimSuffix "-") | quote }}
  labels:
    {{- include "papita.labels" (dict "root" $root) | nindent 4 }}
  {{- with $pr.annotations }}
  annotations:
    {{- toYaml . | nindent 4 }}
  {{- end }}
spec:
  parentRefs:
    {{- toYaml (list $parent) | nindent 4 }}
  hostnames:
    {{- toYaml $pr.hostnames | nindent 4 }}
  rules:
    {{- toYaml $rules | nindent 4 }}
{{- end }}
{{- end }}
{{- end -}}
