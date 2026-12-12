{{/* Reserved NetworkPolicy tokens; component and job names may not use them ("papita.validate" also reserves default-deny). */}}
{{- define "papita.networkpolicy.reserved" -}}
{{- toJson (list "release" "ingress" "gateway" "dns" "database" "redis" "https" "orchestrator") -}}
{{- end -}}

{{/*
Release-wide default deny: every pod of the release, ingress and egress, no rules.
Per-component policies below add the explicit allows. Call with the root context.
*/}}
{{- define "papita.networkpolicy.defaultDeny" -}}
{{- $v := include "papita.values" . | fromJson -}}
{{- if $v.networkPolicy.enabled }}
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: {{ printf "%s-default-deny" (include "papita.fullname" . | trunc 50 | trimSuffix "-") | quote }}
  labels:
    {{- include "papita.labels" (dict "root" .) | nindent 4 }}
spec:
  podSelector:
    matchLabels:
      {{- include "papita.selectorLabels" (dict "root" .) | nindent 6 }}
  policyTypes:
    - Ingress
    - Egress
{{- end }}
{{- end -}}

{{/*
Per-component (or per-job) NetworkPolicy: denies everything not listed.

networkPolicy.ingressFrom (default [release] when the component has a port, [] otherwise):
  release   any pod of this release
  <name>    pods of that component/job of this release
  ingress   the ingress controller namespace (networkPolicy.ingressController.namespace)
  gateway   the public Gateway namespace (publicRoute.gateway.namespace)
Allowed ports are the component port; the metrics port is opened only to networkPolicy.apiServerCidrs.

networkPolicy.egress (default [dns]):
  dns           cluster DNS (networkPolicy.dnsNamespace + dnsPodSelector), UDP/TCP 53
  release       any pod of this release
  <component>   that component on its port
  database      datastores.postgres (in-cluster podSelector or externalCidr)
  redis         datastores.redis (in-cluster podSelector or externalCidr)
  https         0.0.0.0/0 minus networkPolicy.httpsEgress.exceptCidrs on httpsEgress.ports
                (requires networkPolicy.httpsEgress.enabled=true)
  orchestrator  networkPolicy.orchestrator namespace/port (requires orchestrator.enabled=true)
  <rule>        a named rule from networkPolicy.egressRules ({cidrs: [...], ports: [...]})
extraIngress / extraEgress are appended verbatim.

The policy of a pre hook Job is itself a pre-sync hook (weight -10), so it isolates the Job even on
the first install, before the release default deny exists.

Call with: (dict "root" $ "name" "api" ["component" $raw | "job" $raw]).
*/}}
{{- define "papita.networkpolicy" -}}
{{- $r := include "papita.resolve" . | fromJson -}}
{{- $root := .root -}}
{{- $v := $r.v -}}
{{- $c := $r.c -}}
{{- $np := $v.networkPolicy -}}
{{- if and $np.enabled $c.enabled }}
{{- $cnp := $c.networkPolicy | default dict -}}
{{- $known := concat (keys $v.components) (keys $v.jobs) -}}
{{- $releasePeer := dict "podSelector" (dict "matchLabels" (include "papita.selectorLabels" (dict "root" $root) | fromYaml)) -}}
{{- /* ingress */ -}}
{{- $ingressFrom := list -}}
{{- if hasKey $cnp "ingressFrom" -}}
{{- $ingressFrom = $cnp.ingressFrom | default list -}}
{{- else if $c.port -}}
{{- $ingressFrom = list "release" -}}
{{- end -}}
{{- if and $ingressFrom (not $c.port) -}}
{{- fail (printf "papita: %s.networkPolicy.ingressFrom is set but the component has no port" $c._path) -}}
{{- end -}}
{{- $peers := list -}}
{{- range $tok := $ingressFrom -}}
{{- if eq $tok "release" -}}
{{- $peers = append $peers $releasePeer -}}
{{- else if eq $tok "ingress" -}}
{{- $peers = append $peers (dict "namespaceSelector" (dict "matchLabels" (dict "kubernetes.io/metadata.name" $np.ingressController.namespace))) -}}
{{- else if eq $tok "gateway" -}}
{{- $peers = append $peers (dict "namespaceSelector" (dict "matchLabels" (dict "kubernetes.io/metadata.name" $v.publicRoute.gateway.namespace))) -}}
{{- else if has $tok $known -}}
{{- $peers = append $peers (dict "podSelector" (dict "matchLabels" (include "papita.selectorLabels" (dict "root" $root "name" $tok) | fromYaml))) -}}
{{- else -}}
{{- fail (printf "papita: %s.networkPolicy.ingressFrom has unknown entry %q (use release, ingress, gateway or a component/job name)" $c._path $tok) -}}
{{- end -}}
{{- end -}}
{{- $ingress := list -}}
{{- if $peers -}}
{{- $ingress = append $ingress (dict "from" $peers "ports" (list (dict "protocol" "TCP" "port" (int $c.port)))) -}}
{{- end -}}
{{- if and $c.metrics.enabled $np.apiServerCidrs -}}
{{- $blocks := list -}}
{{- range $np.apiServerCidrs -}}
{{- $blocks = append $blocks (dict "ipBlock" (dict "cidr" .)) -}}
{{- end -}}
{{- $ingress = append $ingress (dict "from" $blocks "ports" (list (dict "protocol" "TCP" "port" (int $c.metrics.port)))) -}}
{{- end -}}
{{- $ingress = concat $ingress ($cnp.extraIngress | default list) -}}
{{- /* egress */ -}}
{{- $egress := list -}}
{{- range $tok := ($cnp.egress | default list) -}}
{{- if eq $tok "dns" -}}
{{- $to := dict "namespaceSelector" (dict "matchLabels" (dict "kubernetes.io/metadata.name" $np.dnsNamespace)) -}}
{{- with $np.dnsPodSelector -}}
{{- $_ := set $to "podSelector" (dict "matchLabels" .) -}}
{{- end -}}
{{- $egress = append $egress (dict "to" (list $to) "ports" (list (dict "protocol" "UDP" "port" 53) (dict "protocol" "TCP" "port" 53))) -}}
{{- else if eq $tok "release" -}}
{{- $egress = append $egress (dict "to" (list $releasePeer)) -}}
{{- else if or (eq $tok "database") (eq $tok "redis") -}}
{{- $dsName := ternary "postgres" "redis" (eq $tok "database") -}}
{{- $ds := index $v.datastores $dsName -}}
{{- $to := dict -}}
{{- if $ds.inCluster -}}
{{- $to = dict "podSelector" (dict "matchLabels" $ds.podSelector) -}}
{{- else if $ds.externalCidr -}}
{{- $to = dict "ipBlock" (dict "cidr" $ds.externalCidr) -}}
{{- else -}}
{{- fail (printf "papita: %s.networkPolicy.egress uses %q but datastores.%s has neither inCluster=true nor externalCidr" $c._path $tok $dsName) -}}
{{- end -}}
{{- $egress = append $egress (dict "to" (list $to) "ports" (list (dict "protocol" "TCP" "port" (int $ds.port)))) -}}
{{- else if eq $tok "https" -}}
{{- if not $np.httpsEgress.enabled -}}
{{- fail (printf "papita: %s.networkPolicy.egress uses \"https\" but networkPolicy.httpsEgress.enabled is false" $c._path) -}}
{{- end -}}
{{- $ports := list -}}
{{- range $np.httpsEgress.ports -}}
{{- $ports = append $ports (dict "protocol" "TCP" "port" (int .)) -}}
{{- end -}}
{{- $egress = append $egress (dict "to" (list (dict "ipBlock" (dict "cidr" "0.0.0.0/0" "except" $np.httpsEgress.exceptCidrs))) "ports" $ports) -}}
{{- else if eq $tok "orchestrator" -}}
{{- if not $np.orchestrator.enabled -}}
{{- fail (printf "papita: %s.networkPolicy.egress uses \"orchestrator\" but networkPolicy.orchestrator.enabled is false" $c._path) -}}
{{- end -}}
{{- $to := dict "namespaceSelector" (dict "matchLabels" (dict "kubernetes.io/metadata.name" $np.orchestrator.namespace)) -}}
{{- with $np.orchestrator.podSelector -}}
{{- $_ := set $to "podSelector" (dict "matchLabels" .) -}}
{{- end -}}
{{- $egress = append $egress (dict "to" (list $to) "ports" (list (dict "protocol" "TCP" "port" (int $np.orchestrator.port)))) -}}
{{- else if hasKey $v.components $tok -}}
{{- $target := include "papita.effective" (dict "root" $root "v" $v "name" $tok "component" (index $v.components $tok)) | fromJson -}}
{{- if not $target.port -}}
{{- fail (printf "papita: %s.networkPolicy.egress targets component %q, which has no port" $c._path $tok) -}}
{{- end -}}
{{- $egress = append $egress (dict "to" (list (dict "podSelector" (dict "matchLabels" (include "papita.selectorLabels" (dict "root" $root "name" $tok) | fromYaml)))) "ports" (list (dict "protocol" "TCP" "port" (int $target.port)))) -}}
{{- else if hasKey ($np.egressRules | default dict) $tok -}}
{{- $rule := index $np.egressRules $tok -}}
{{- if not (and $rule.cidrs $rule.ports) -}}
{{- fail (printf "papita: networkPolicy.egressRules.%s needs cidrs and ports" $tok) -}}
{{- end -}}
{{- $blocks := list -}}
{{- range $rule.cidrs -}}
{{- $blocks = append $blocks (dict "ipBlock" (dict "cidr" .)) -}}
{{- end -}}
{{- $ports := list -}}
{{- range $rule.ports -}}
{{- if kindIs "map" . -}}
{{- $ports = append $ports (dict "protocol" (.protocol | default "TCP") "port" (int .port)) -}}
{{- else -}}
{{- $ports = append $ports (dict "protocol" "TCP" "port" (int .)) -}}
{{- end -}}
{{- end -}}
{{- $egress = append $egress (dict "to" $blocks "ports" $ports) -}}
{{- else -}}
{{- fail (printf "papita: %s.networkPolicy.egress has unknown entry %q (use dns, release, database, redis, https, orchestrator, a component name or a networkPolicy.egressRules name)" $c._path $tok) -}}
{{- end -}}
{{- end -}}
{{- $egress = concat $egress ($cnp.extraEgress | default list) }}
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: {{ $c._full | quote }}
  labels:
    {{- include "papita.labels" (dict "root" $root "name" $c._name) | nindent 4 }}
  {{- if and $c._job (eq (toString $c.hook) "pre") }}
  annotations:
    {{- include "papita.setupHookAnnotations" $v | nindent 4 }}
  {{- end }}
spec:
  podSelector:
    matchLabels:
      {{- include "papita.selectorLabels" (dict "root" $root "name" $c._name) | nindent 6 }}
  policyTypes:
    - Ingress
    - Egress
  {{- with $ingress }}
  ingress:
    {{- toYaml . | nindent 4 }}
  {{- end }}
  {{- with $egress }}
  egress:
    {{- toYaml . | nindent 4 }}
  {{- end }}
{{- end }}
{{- end -}}
