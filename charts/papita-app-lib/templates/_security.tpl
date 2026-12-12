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
{{- range $key := list "runAsUser" "runAsGroup" -}}
{{- if and (hasKey $pod $key) (not (kindIs "invalid" (index $pod $key))) (eq (int (index $pod $key)) 0) -}}
{{- $out = append $out (dict "scope" "pod" "key" $key "value" "0") -}}
{{- end -}}
{{- end -}}
{{- if eq (toString (dig "windowsOptions" "hostProcess" "" $pod)) "true" -}}
{{- $out = append $out (dict "scope" "pod" "key" "windowsOptions.hostProcess" "value" "true") -}}
{{- end -}}
{{- $seccomp := toString (dig "seccompProfile" "type" "" $pod) -}}
{{- if not (has $seccomp (list "RuntimeDefault" "Localhost")) -}}
{{- $out = append $out (dict "scope" "pod" "key" "seccompProfile.type" "value" $seccomp) -}}
{{- end -}}
{{- $out = concat $out (include "papita.security.lsmFindings" (dict "scope" "pod" "ctx" $pod) | fromJsonArray) -}}
{{- with index $pod "sysctls" -}}
{{- $out = append $out (dict "scope" "pod" "key" "sysctls" "value" (toJson .)) -}}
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
{{- range $key := list "runAsUser" "runAsGroup" -}}
{{- if and (hasKey $ctr $key) (not (kindIs "invalid" (index $ctr $key))) (eq (int (index $ctr $key)) 0) -}}
{{- $out = append $out (dict "scope" "container" "key" $key "value" "0") -}}
{{- end -}}
{{- end -}}
{{- if eq (toString (dig "windowsOptions" "hostProcess" "" $ctr)) "true" -}}
{{- $out = append $out (dict "scope" "container" "key" "windowsOptions.hostProcess" "value" "true") -}}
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
{{- $out = concat $out (include "papita.security.lsmFindings" (dict "scope" "container" "ctx" $ctr) | fromJsonArray) -}}
{{- $procMount := toString (index $ctr "procMount" | default "") -}}
{{- if and $procMount (ne $procMount "Default") -}}
{{- $out = append $out (dict "scope" "container" "key" "procMount" "value" $procMount) -}}
{{- end -}}
{{- if eq (toString .automount) "true" -}}
{{- $out = append $out (dict "scope" "sa" "key" "automountServiceAccountToken" "value" "true") -}}
{{- end -}}
{{- toJson $out -}}
{{- end -}}

{{/*
AppArmor and SELinux weakenings of one security context: appArmorProfile.type other than
RuntimeDefault/Localhost, seLinuxOptions.type outside the Pod Security baseline allowlist
(container_t, container_init_t, container_kvm_t, container_engine_t; container_runtime_t is
unconfined), and any seLinuxOptions.user or .role. Unset fields keep the runtime default.
Call with: (dict "scope" "pod"|"container" "ctx" $securityContext). Returns a JSON list.
*/}}
{{- define "papita.security.lsmFindings" -}}
{{- $out := list -}}
{{- $appArmor := toString (dig "appArmorProfile" "type" "" .ctx) -}}
{{- if and $appArmor (not (has $appArmor (list "RuntimeDefault" "Localhost"))) -}}
{{- $out = append $out (dict "scope" .scope "key" "appArmorProfile.type" "value" $appArmor) -}}
{{- end -}}
{{- $seLinux := toString (dig "seLinuxOptions" "type" "" .ctx | default "") -}}
{{- if and $seLinux (not (has $seLinux (list "container_t" "container_init_t" "container_kvm_t" "container_engine_t"))) -}}
{{- $out = append $out (dict "scope" .scope "key" "seLinuxOptions.type" "value" $seLinux) -}}
{{- end -}}
{{- range $field := list "user" "role" -}}
{{- $val := toString (dig "seLinuxOptions" $field "" $.ctx | default "") -}}
{{- if $val -}}
{{- $out = append $out (dict "scope" $.scope "key" (printf "seLinuxOptions.%s" $field) "value" $val) -}}
{{- end -}}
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

{{/*
Per-component opt-outs as a JSON list of "<path>.<key>=<value>" strings: security context weakenings,
a projected serviceAccountToken volume (a token mount, like automountServiceAccountToken=true), a
probe or lifecycle handler with httpGet.host/tcpSocket.host (Pod Security baseline forbids it), an
extraIngress/extraEgress rule that allows every peer, a legacy AppArmor annotation other than
runtime/default or localhost/*, and a Service type other than ClusterIP. Call with: (dict "c" $component).
*/}}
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
{{- range $vol := $c.extraVolumes | default list -}}
{{- $projected := and (kindIs "map" $vol) (index $vol "projected") -}}
{{- if kindIs "map" $projected -}}
{{- range $src := $projected.sources | default list -}}
{{- if and (kindIs "map" $src) (hasKey $src "serviceAccountToken") -}}
{{- $out = append $out (printf "%s.extraVolumes.%s.projected.serviceAccountToken=true" $c._path (toString $vol.name)) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- $probes := include "papita.probes" (dict "c" $c) | fromYaml -}}
{{- range $kind := keys $probes | sortAlpha -}}
{{- $out = concat $out (include "papita.security.handlerHosts" (dict "path" (printf "%s.probes.%s" $c._path (trimSuffix "Probe" $kind)) "handler" (index $probes $kind)) | fromJsonArray) -}}
{{- end -}}
{{- $lifecycle := $c.lifecycle | default dict -}}
{{- if kindIs "map" $lifecycle -}}
{{- range $hook := keys $lifecycle | sortAlpha -}}
{{- $out = concat $out (include "papita.security.handlerHosts" (dict "path" (printf "%s.lifecycle.%s" $c._path $hook) "handler" (index $lifecycle $hook)) | fromJsonArray) -}}
{{- end -}}
{{- end -}}
{{- $cnp := $c.networkPolicy | default dict -}}
{{- $out = concat $out (include "papita.security.openRules" (dict "path" (printf "%s.networkPolicy.extraIngress" $c._path) "rules" $cnp.extraIngress "peers" "from") | fromJsonArray) -}}
{{- $out = concat $out (include "papita.security.openRules" (dict "path" (printf "%s.networkPolicy.extraEgress" $c._path) "rules" $cnp.extraEgress "peers" "to") | fromJsonArray) -}}
{{- $annotations := $c.podAnnotations | default dict -}}
{{- range $k := keys $annotations | sortAlpha -}}
{{- $val := toString (index $annotations $k) -}}
{{- if and (hasPrefix "container.apparmor.security.beta.kubernetes.io/" $k) (ne $val "runtime/default") (not (hasPrefix "localhost/" $val)) -}}
{{- $out = append $out (printf "%s.podAnnotations.%s=%s" $c._path $k $val) -}}
{{- end -}}
{{- end -}}
{{- $serviceType := toString ($c.service.type | default "ClusterIP") -}}
{{- if and (not $c._job) (ne $serviceType "ClusterIP") -}}
{{- $out = append $out (printf "%s.service.type=%s" $c._path $serviceType) -}}
{{- end -}}
{{- toJson $out -}}
{{- end -}}

{{/*
httpGet.host / tcpSocket.host of one probe or lifecycle handler as a JSON list of opt-out strings
(the kubelet would connect to that host instead of the pod). Call with: (dict "path" $p "handler" $h).
*/}}
{{- define "papita.security.handlerHosts" -}}
{{- $out := list -}}
{{- if kindIs "map" .handler -}}
{{- range $type := list "httpGet" "tcpSocket" -}}
{{- $action := index $.handler $type -}}
{{- if kindIs "map" $action -}}
{{- $host := toString ($action.host | default "") -}}
{{- if $host -}}
{{- $out = append $out (printf "%s.%s.host=%s" $.path $type $host) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- toJson $out -}}
{{- end -}}

{{/* "true" when .cidr is world-wide (any /0, for example 0.0.0.0/0 or ::/0). Call with: (dict "cidr" $cidr). */}}
{{- define "papita.security.isWorldCidr" -}}
{{- if hasSuffix "/0" (trim (toString .cidr)) -}}true{{- end -}}
{{- end -}}

{{/*
Raw NetworkPolicy rules (extraIngress / extraEgress) that open the workload to everyone, as a JSON list
of opt-out strings: a rule without peers (no or empty from/to matches every peer), an empty peer {},
an ipBlock with a world-wide CIDR, or an empty namespaceSelector (every namespace).
Call with: (dict "path" "components.api.networkPolicy.extraIngress" "rules" $rules "peers" "from"|"to").
*/}}
{{- define "papita.security.openRules" -}}
{{- $out := list -}}
{{- range $i, $rule := .rules | default list -}}
{{- $rpath := printf "%s[%d]" $.path $i -}}
{{- if not (kindIs "map" $rule) -}}
{{- $out = append $out (printf "%s=%s" $rpath (toJson $rule)) -}}
{{- else -}}
{{- $peers := index $rule $.peers | default list -}}
{{- if not $peers -}}
{{- $out = append $out (printf "%s.%s=any" $rpath $.peers) -}}
{{- end -}}
{{- range $j, $peer := $peers -}}
{{- $ppath := printf "%s.%s[%d]" $rpath $.peers $j -}}
{{- if not (and (kindIs "map" $peer) $peer) -}}
{{- $out = append $out (printf "%s=%s" $ppath (toJson $peer)) -}}
{{- else -}}
{{- $block := index $peer "ipBlock" -}}
{{- if and (kindIs "map" $block) (include "papita.security.isWorldCidr" (dict "cidr" $block.cidr)) -}}
{{- $out = append $out (printf "%s.ipBlock.cidr=%s" $ppath (toString $block.cidr)) -}}
{{- end -}}
{{- if hasKey $peer "namespaceSelector" -}}
{{- $ns := index $peer "namespaceSelector" | default dict -}}
{{- if not (and (kindIs "map" $ns) (or $ns.matchLabels $ns.matchExpressions)) -}}
{{- $out = append $out (printf "%s.namespaceSelector={}" $ppath) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- toJson $out -}}
{{- end -}}

{{/*
Every explicit opt-out in the release as a JSON list of strings: per-component opt-outs,
networkPolicy.enabled=false, a world-wide CIDR (any /0) in networkPolicy.apiServerCidrs,
networkPolicy.egressRules, datastores.*.externalCidr or ingress.allowedSourceRanges, an empty
networkPolicy.httpsEgress.exceptCidrs, an ingress without allowedSourceRanges, a public route
published without an origin-verify value or Secret (only possible with originVerify.required=false),
metricsScrape.restrictResourceNames=false and the access.rbac.allow* grants. Call with the root context.
*/}}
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
{{- $np := $v.networkPolicy -}}
{{- if not $np.enabled -}}
{{- $out = append $out "networkPolicy.enabled=false" -}}
{{- end -}}
{{- range $cidr := $np.apiServerCidrs | default list -}}
{{- if include "papita.security.isWorldCidr" (dict "cidr" $cidr) -}}
{{- $out = append $out (printf "networkPolicy.apiServerCidrs=%s" (toString $cidr)) -}}
{{- end -}}
{{- end -}}
{{- if and $np.httpsEgress.enabled (not $np.httpsEgress.exceptCidrs) -}}
{{- $out = append $out "networkPolicy.httpsEgress.exceptCidrs=[]" -}}
{{- end -}}
{{- range $rname := keys ($np.egressRules | default dict) | sortAlpha -}}
{{- range $cidr := (index $np.egressRules $rname | default dict).cidrs | default list -}}
{{- if include "papita.security.isWorldCidr" (dict "cidr" $cidr) -}}
{{- $out = append $out (printf "networkPolicy.egressRules.%s.cidrs=%s" $rname (toString $cidr)) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- range $ds := list "postgres" "redis" -}}
{{- $cidr := (index $v.datastores $ds | default dict).externalCidr -}}
{{- if include "papita.security.isWorldCidr" (dict "cidr" $cidr) -}}
{{- $out = append $out (printf "datastores.%s.externalCidr=%s" $ds (toString $cidr)) -}}
{{- end -}}
{{- end -}}
{{- if eq (toString $v.ingress.enabled) "true" -}}
{{- if not $v.ingress.allowedSourceRanges -}}
{{- $out = append $out "ingress.allowedSourceRanges=[]" -}}
{{- end -}}
{{- range $cidr := $v.ingress.allowedSourceRanges | default list -}}
{{- if include "papita.security.isWorldCidr" (dict "cidr" $cidr) -}}
{{- $out = append $out (printf "ingress.allowedSourceRanges=%s" (toString $cidr)) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- $ov := $v.publicRoute.originVerify -}}
{{- if and (eq (toString $v.publicRoute.enabled) "true") (not (or $ov.value $ov.existingSecret)) -}}
{{- $out = append $out "publicRoute.originVerify.required=false" -}}
{{- end -}}
{{- $ms := $v.metricsScrape -}}
{{- if and $ms.enabled ($ms.scraperServiceAccount | default dict).name (eq (toString $ms.restrictResourceNames) "false") -}}
{{- $out = append $out "metricsScrape.restrictResourceNames=false" -}}
{{- end -}}
{{- if eq (toString $v.access.rbac.enabled) "true" -}}
{{- range $flag := list "allowSecrets" "allowExec" "allowJobCreate" "allowDeploymentPatch" -}}
{{- if eq (toString (index $v.access.rbac $flag)) "true" -}}
{{- $out = append $out (printf "access.rbac.%s=true" $flag) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- toJson $out -}}
{{- end -}}

{{/*
Fail on an extraVolumes entry without a name or with a volume type outside the allowlist (hostPath,
NFS, iSCSI and every other node or network volume are rejected in every environment).
Call with: (dict "c" $component).
*/}}
{{- define "papita.validate.extraVolumes" -}}
{{- $c := .c -}}
{{- $allowed := list "emptyDir" "configMap" "secret" "projected" "downwardAPI" "csi" "ephemeral" "persistentVolumeClaim" -}}
{{- range $vol := $c.extraVolumes | default list -}}
{{- if not (and (kindIs "map" $vol) $vol.name) -}}
{{- fail (printf "papita: %s.extraVolumes entries must be maps with a name" $c._path) -}}
{{- end -}}
{{- include "papita.validate.format" (dict "path" (printf "%s.extraVolumes[].name" $c._path) "value" $vol.name "format" "dnsLabel") -}}
{{- range $k := keys $vol | sortAlpha -}}
{{- if and (ne $k "name") (not (has $k $allowed)) -}}
{{- fail (printf "papita: %s.extraVolumes.%s uses volume type %q, which is not allowed in any environment (allowed: %s)" $c._path (toString $vol.name) $k (join ", " $allowed)) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/*
Fail on component scalars that are written into manifests but are not in their Kubernetes format
(names, enums, quantities); see "papita.validate.format". Call with: (dict "c" $component).
*/}}
{{- define "papita.validate.componentFormats" -}}
{{- $c := .c -}}
{{- $p := $c._path -}}
{{- range $key, $val := dict "priorityClassName" $c.priorityClassName "serviceAccount.name" $c.serviceAccount.name "persistence.storageClass" $c.persistence.storageClass -}}
{{- include "papita.validate.format" (dict "path" (printf "%s.%s" $p $key) "value" $val "format" "dnsSubdomain") -}}
{{- end -}}
{{- include "papita.validate.format" (dict "path" (printf "%s.persistence.size" $p) "value" $c.persistence.size "format" "quantity") -}}
{{- include "papita.validate.enum" (dict "path" (printf "%s.image.pullPolicy" $p) "value" ($c.image | default dict).pullPolicy "allowed" (list "Always" "IfNotPresent" "Never")) -}}
{{- include "papita.validate.enum" (dict "path" (printf "%s.service.type" $p) "value" $c.service.type "allowed" (list "ClusterIP" "NodePort" "LoadBalancer")) -}}
{{- include "papita.validate.enum" (dict "path" (printf "%s.concurrencyPolicy" $p) "value" $c.concurrencyPolicy "allowed" (list "Allow" "Forbid" "Replace")) -}}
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
