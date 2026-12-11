{{/*
Weakenings of the hardened baseline found in a pod/container security context, as a JSON list of
{scope: pod|container|sa, key, value}. Call with: (dict "pod" $pod "container" $ctr "automount" $bool).
*/}}
{{- define "papita.security.findings" -}}
{{- $out := list -}}
{{- $pod := .pod | default dict -}}
{{- $ctr := .container | default dict -}}
{{- if ne (toString (index $pod "runAsNonRoot")) "true" -}}
{{- $out = append $out (dict "scope" "pod" "key" "runAsNonRoot" "value" (toString (index $pod "runAsNonRoot"))) -}}
{{- end -}}
{{- if and (hasKey $pod "runAsUser") (eq (int (index $pod "runAsUser")) 0) -}}
{{- $out = append $out (dict "scope" "pod" "key" "runAsUser" "value" "0") -}}
{{- end -}}
{{- $seccomp := toString (dig "seccompProfile" "type" "" $pod) -}}
{{- if not (has $seccomp (list "RuntimeDefault" "Localhost")) -}}
{{- $out = append $out (dict "scope" "pod" "key" "seccompProfile.type" "value" $seccomp) -}}
{{- end -}}
{{- if ne (toString (index $ctr "allowPrivilegeEscalation")) "false" -}}
{{- $out = append $out (dict "scope" "container" "key" "allowPrivilegeEscalation" "value" (toString (index $ctr "allowPrivilegeEscalation"))) -}}
{{- end -}}
{{- if ne (toString (index $ctr "readOnlyRootFilesystem")) "true" -}}
{{- $out = append $out (dict "scope" "container" "key" "readOnlyRootFilesystem" "value" (toString (index $ctr "readOnlyRootFilesystem"))) -}}
{{- end -}}
{{- if eq (toString (index $ctr "privileged")) "true" -}}
{{- $out = append $out (dict "scope" "container" "key" "privileged" "value" "true") -}}
{{- end -}}
{{- if eq (toString (index $ctr "runAsNonRoot")) "false" -}}
{{- $out = append $out (dict "scope" "container" "key" "runAsNonRoot" "value" "false") -}}
{{- end -}}
{{- if and (hasKey $ctr "runAsUser") (eq (int (index $ctr "runAsUser")) 0) -}}
{{- $out = append $out (dict "scope" "container" "key" "runAsUser" "value" "0") -}}
{{- end -}}
{{- $ctrSeccomp := toString (dig "seccompProfile" "type" "" $ctr) -}}
{{- if and $ctrSeccomp (not (has $ctrSeccomp (list "RuntimeDefault" "Localhost"))) -}}
{{- $out = append $out (dict "scope" "container" "key" "seccompProfile.type" "value" $ctrSeccomp) -}}
{{- end -}}
{{- $caps := index $ctr "capabilities" | default dict -}}
{{- if not (has "ALL" (index $caps "drop" | default list)) -}}
{{- $out = append $out (dict "scope" "container" "key" "capabilities.drop" "value" (toJson (index $caps "drop" | default list))) -}}
{{- end -}}
{{- with index $caps "add" -}}
{{- $out = append $out (dict "scope" "container" "key" "capabilities.add" "value" (toJson .)) -}}
{{- end -}}
{{- if eq (toString .automount) "true" -}}
{{- $out = append $out (dict "scope" "sa" "key" "automountServiceAccountToken" "value" "true") -}}
{{- end -}}
{{- toJson $out -}}
{{- end -}}

{{/* Fail on any global weakening of security.*: opt-outs are per component only. Call with effective values. */}}
{{- define "papita.security.validateGlobal" -}}
{{- $s := .security -}}
{{- $findings := include "papita.security.findings" (dict "pod" $s.podSecurityContext "container" $s.containerSecurityContext "automount" $s.automountServiceAccountToken) | fromJsonArray -}}
{{- range $findings -}}
{{- $key := "" -}}
{{- $hint := "" -}}
{{- if eq .scope "pod" -}}
{{- $key = printf "security.podSecurityContext.%s" .key -}}
{{- $hint = printf "components.<name>.podSecurityContext.%s" .key -}}
{{- else if eq .scope "container" -}}
{{- $key = printf "security.containerSecurityContext.%s" .key -}}
{{- $hint = printf "components.<name>.securityContext.%s" .key -}}
{{- else -}}
{{- $key = "security.automountServiceAccountToken" -}}
{{- $hint = "components.<name>.automountServiceAccountToken" -}}
{{- end -}}
{{- fail (printf "papita: %s=%s is a global security opt-out, which is not allowed; set %s on the component that needs it" $key .value $hint) -}}
{{- end -}}
{{- if ne (toString $s.tmpEmptyDir) "true" -}}
{{- fail "papita: security.tmpEmptyDir cannot be disabled; every pod gets a writable /tmp emptyDir (tune security.tmpSizeLimit or components.<name>.tmpSizeLimit)" -}}
{{- end -}}
{{- end -}}

{{/* Per-component opt-outs as a JSON list of "<path>.<key>=<value>" strings. Call with: (dict "c" $component). */}}
{{- define "papita.security.componentOptOuts" -}}
{{- $c := .c -}}
{{- $out := list -}}
{{- $findings := include "papita.security.findings" (dict "pod" $c._pod "container" $c._container "automount" $c._automount) | fromJsonArray -}}
{{- range $findings -}}
{{- if eq .scope "pod" -}}
{{- $out = append $out (printf "%s.podSecurityContext.%s=%s" $c._path .key .value) -}}
{{- else if eq .scope "container" -}}
{{- $out = append $out (printf "%s.securityContext.%s=%s" $c._path .key .value) -}}
{{- else -}}
{{- $out = append $out (printf "%s.automountServiceAccountToken=%s" $c._path .value) -}}
{{- end -}}
{{- end -}}
{{- toJson $out -}}
{{- end -}}

{{/* Every explicit opt-out in the release as a JSON list of strings. Call with the root context. */}}
{{- define "papita.optOuts" -}}
{{- $root := . -}}
{{- $v := include "papita.values" $root | fromJson -}}
{{- $out := list -}}
{{- range $name := keys $v.components | sortAlpha -}}
{{- $c := include "papita.effective" (dict "root" $root "v" $v "name" $name "component" (index $v.components $name)) | fromJson -}}
{{- if $c.enabled -}}
{{- $out = concat $out (include "papita.security.componentOptOuts" (dict "c" $c) | fromJsonArray) -}}
{{- end -}}
{{- end -}}
{{- range $name := keys $v.jobs | sortAlpha -}}
{{- $c := include "papita.effective" (dict "root" $root "v" $v "name" $name "job" (index $v.jobs $name)) | fromJson -}}
{{- if $c.enabled -}}
{{- $out = concat $out (include "papita.security.componentOptOuts" (dict "c" $c) | fromJsonArray) -}}
{{- end -}}
{{- end -}}
{{- if not $v.networkPolicy.enabled -}}
{{- $out = append $out "networkPolicy.enabled=false" -}}
{{- end -}}
{{- toJson $out -}}
{{- end -}}

{{/* Fail unless requests.cpu, requests.memory and limits.memory are set. Call with: (dict "c" $component). */}}
{{- define "papita.validate.resources" -}}
{{- $c := .c -}}
{{- $r := $c.resources | default dict -}}
{{- $req := $r.requests | default dict -}}
{{- $lim := $r.limits | default dict -}}
{{- if not (and $req.cpu $req.memory $lim.memory) -}}
{{- fail (printf "papita: %s.resources must set requests.cpu, requests.memory and limits.memory" $c._path) -}}
{{- end -}}
{{- end -}}
