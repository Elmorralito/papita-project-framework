{{/*
Role + RoleBinding that lets a scraper ServiceAccount (usually a Prometheus outside the cluster) read
/metrics through the API service proxy:
  /api/v1/namespaces/<ns>/services/<svc>:<port>/proxy/metrics
Only `services/proxy get` is granted. With metricsScrape.restrictResourceNames (default true) the
rule is limited to the Services of components with metrics.enabled, by name, name:port and
name:portName (the proxy request name includes the port). restrictResourceNames=false grants it on
every Service of the namespace and is an opt-out ("papita.optOuts"). Rendered when metricsScrape.enabled,
scraperServiceAccount.name is set and at least one component exposes metrics.
Call with the root context.
*/}}
{{- define "papita.metricsRbac" -}}
{{- $root := . -}}
{{- $v := include "papita.values" $root | fromJson -}}
{{- $ms := $v.metricsScrape -}}
{{- $sa := $ms.scraperServiceAccount | default dict -}}
{{- if and $ms.enabled $sa.name -}}
{{- if not $sa.namespace -}}
{{- fail "papita: metricsScrape.scraperServiceAccount.namespace is required when scraperServiceAccount.name is set" -}}
{{- end -}}
{{- $names := list -}}
{{- range $name := keys $v.components | sortAlpha -}}
{{- $c := include "papita.effective" (dict "root" $root "v" $v "name" $name "component" (index $v.components $name)) | fromJson -}}
{{- if and $c.enabled (eq (toString $c.kind) "deployment") $c.metrics.enabled -}}
{{- $port := int $c.metrics.port -}}
{{- $portName := "metrics" -}}
{{- if eq $port (int $c.port) -}}
{{- $port = int ($c.service.port | default $c.port) -}}
{{- $portName = "http" -}}
{{- end -}}
{{- $names = concat $names (list $c._full (printf "%s:%d" $c._full $port) (printf "%s:%s" $c._full $portName)) -}}
{{- end -}}
{{- end -}}
{{- if $names -}}
{{- $roleName := printf "%s-metrics-proxy" (include "papita.fullname" $root | trunc 49 | trimSuffix "-") -}}
{{- $rule := dict "apiGroups" (list "") "resources" (list "services/proxy") "verbs" (list "get") -}}
{{- if ne (toString $ms.restrictResourceNames) "false" -}}
{{- $_ := set $rule "resourceNames" $names -}}
{{- end }}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: {{ $roleName | quote }}
  labels:
    {{- include "papita.labels" (dict "root" $root "name" "metrics") | nindent 4 }}
rules:
  {{- toYaml (list $rule) | nindent 2 }}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: {{ $roleName | quote }}
  labels:
    {{- include "papita.labels" (dict "root" $root "name" "metrics") | nindent 4 }}
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: Role
  name: {{ $roleName | quote }}
subjects:
  - kind: ServiceAccount
    name: {{ $sa.name | quote }}
    namespace: {{ $sa.namespace | quote }}
{{- end }}
{{- end }}
{{- end -}}

{{/*
RBAC subjects from a list of Group names (strings) or full subject maps ({kind, name, apiGroup, namespace}).
Call with: (dict "subjects" $list). Renders a YAML list.
*/}}
{{- define "papita.rbacSubjects" -}}
{{- $out := list -}}
{{- range .subjects -}}
{{- if kindIs "map" . -}}
{{- $s := deepCopy . -}}
{{- if and (ne (toString $s.kind) "ServiceAccount") (not $s.apiGroup) -}}
{{- $_ := set $s "apiGroup" "rbac.authorization.k8s.io" -}}
{{- end -}}
{{- $out = append $out $s -}}
{{- else -}}
{{- $out = append $out (dict "kind" "Group" "name" (toString .) "apiGroup" "rbac.authorization.k8s.io") -}}
{{- end -}}
{{- end -}}
{{- toYaml $out -}}
{{- end -}}

{{/*
Namespaced human access (access.rbac.enabled, default false): an operator Role and a read-only viewer
Role, bound to access.rbac.operators / access.rbac.viewers. No ClusterRole is ever rendered.
The operator can read the release's objects (not Secrets), delete pods, port-forward, delete Jobs, and
scale only this release's Deployments (deployments/scale by resourceNames). Grants that expose Secret
values are off by default and each is an opt-out (fails in production without security.allowInsecure):
  allowSecrets          secrets get/list
  allowExec             pods/exec and pods/attach create
  allowJobCreate        jobs create (for example kubectl create job --from=cronjob/...)
  allowDeploymentPatch  deployments patch/update by resourceNames (for example kubectl rollout restart);
                        editing the pod template can mount any Secret or ServiceAccount of the namespace
Call with the root context.
*/}}
{{- define "papita.accessRbac" -}}
{{- $root := . -}}
{{- $v := include "papita.values" $root | fromJson -}}
{{- $rbac := $v.access.rbac -}}
{{- if eq (toString $rbac.enabled) "true" -}}
{{- $prefix := include "papita.fullname" $root | trunc 54 | trimSuffix "-" -}}
{{- $read := list "get" "list" "watch" -}}
{{- $deployments := list -}}
{{- range $name := keys $v.components | sortAlpha -}}
{{- $c := include "papita.effective" (dict "root" $root "v" $v "name" $name "component" (index $v.components $name)) | fromJson -}}
{{- if and $c.enabled (eq (toString $c.kind) "deployment") -}}
{{- $deployments = append $deployments $c._full -}}
{{- end -}}
{{- end -}}
{{- $viewer := list
  (dict "apiGroups" (list "") "resources" (list "pods" "pods/log" "services" "endpoints" "events" "persistentvolumeclaims") "verbs" $read)
  (dict "apiGroups" (list "apps") "resources" (list "deployments" "replicasets") "verbs" $read)
  (dict "apiGroups" (list "batch") "resources" (list "jobs" "cronjobs") "verbs" $read)
  (dict "apiGroups" (list "networking.k8s.io") "resources" (list "ingresses" "networkpolicies") "verbs" $read) -}}
{{- $operator := list
  (dict "apiGroups" (list "") "resources" (list "pods" "pods/log" "services" "endpoints" "events" "configmaps" "persistentvolumeclaims") "verbs" $read)
  (dict "apiGroups" (list "") "resources" (list "pods") "verbs" (list "delete"))
  (dict "apiGroups" (list "") "resources" (list "pods/portforward") "verbs" (list "create"))
  (dict "apiGroups" (list "apps") "resources" (list "deployments" "replicasets") "verbs" $read)
  (dict "apiGroups" (list "batch") "resources" (list "jobs" "cronjobs") "verbs" (list "get" "list" "watch" "delete"))
  (dict "apiGroups" (list "networking.k8s.io") "resources" (list "ingresses" "networkpolicies") "verbs" $read) -}}
{{- if $deployments -}}
{{- if eq (toString $rbac.allowDeploymentPatch) "true" -}}
{{- $operator = append $operator (dict "apiGroups" (list "apps") "resources" (list "deployments") "resourceNames" $deployments "verbs" (list "patch" "update")) -}}
{{- end -}}
{{- $operator = append $operator (dict "apiGroups" (list "apps") "resources" (list "deployments/scale") "resourceNames" $deployments "verbs" (list "get" "patch" "update")) -}}
{{- end -}}
{{- if eq (toString $rbac.allowExec) "true" -}}
{{- $operator = append $operator (dict "apiGroups" (list "") "resources" (list "pods/exec" "pods/attach") "verbs" (list "create")) -}}
{{- end -}}
{{- if eq (toString $rbac.allowJobCreate) "true" -}}
{{- $operator = append $operator (dict "apiGroups" (list "batch") "resources" (list "jobs") "verbs" (list "create")) -}}
{{- end -}}
{{- if eq (toString $rbac.allowSecrets) "true" -}}
{{- $operator = append $operator (dict "apiGroups" (list "") "resources" (list "secrets") "verbs" (list "get" "list")) -}}
{{- end -}}
{{- range $role := list (dict "name" "operator" "rules" $operator "subjects" $rbac.operators) (dict "name" "viewer" "rules" $viewer "subjects" $rbac.viewers) }}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: {{ printf "%s-%s" $prefix $role.name | quote }}
  labels:
    {{- include "papita.labels" (dict "root" $root "name" "access") | nindent 4 }}
rules:
  {{- toYaml $role.rules | nindent 2 }}
{{- with $role.subjects }}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: {{ printf "%s-%s" $prefix $role.name | quote }}
  labels:
    {{- include "papita.labels" (dict "root" $root "name" "access") | nindent 4 }}
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: Role
  name: {{ printf "%s-%s" $prefix $role.name | quote }}
subjects:
  {{- include "papita.rbacSubjects" (dict "subjects" .) | nindent 2 }}
{{- end }}
{{- end }}
{{- end }}
{{- end -}}
