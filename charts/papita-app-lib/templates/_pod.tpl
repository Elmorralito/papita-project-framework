{{/*
Env list from a name -> value map. Scalar values become `value`; a map is used as `valueFrom`
(either {valueFrom: {...}} or the valueFrom body itself, e.g. {secretKeyRef: {...}}).
Call with: (dict "env" $map). Renders a YAML list or nothing.
*/}}
{{- define "papita.env" -}}
{{- $env := .env | default dict -}}
{{- $list := list -}}
{{- range $k := keys $env | sortAlpha -}}
{{- $val := index $env $k -}}
{{- if kindIs "map" $val -}}
{{- $list = append $list (dict "name" $k "valueFrom" ($val.valueFrom | default $val)) -}}
{{- else -}}
{{- $list = append $list (dict "name" $k "value" (toString $val)) -}}
{{- end -}}
{{- end -}}
{{- if $list -}}
{{- toYaml $list -}}
{{- end -}}
{{- end -}}

{{/*
startupProbe / readinessProbe / livenessProbe for a component.
probes.<kind>: a path string (HTTP GET on the "http" port, or TCP when probes.type=tcp),
a map with `path` (+ optional `port`), a full probe map (httpGet/tcpSocket/exec/grpc), or false.
String probes are skipped for components without a port.
Call with: (dict "c" $component).
*/}}
{{- define "papita.probes" -}}
{{- $c := .c -}}
{{- $p := $c.probes | default dict -}}
{{- $out := dict -}}
{{- if ne (toString $p.enabled) "false" -}}
{{- $timing := dict
  "startup" (dict "periodSeconds" 10 "failureThreshold" 30 "timeoutSeconds" 3)
  "readiness" (dict "periodSeconds" 10 "failureThreshold" 3 "timeoutSeconds" 3)
  "liveness" (dict "periodSeconds" 20 "failureThreshold" 3 "timeoutSeconds" 3) -}}
{{- range $kind := list "startup" "readiness" "liveness" -}}
{{- $spec := index $p $kind -}}
{{- $probe := dict -}}
{{- if kindIs "string" $spec -}}
{{- if and $spec $c.port -}}
{{- if eq (toString $p.type) "tcp" -}}
{{- $probe = dict "tcpSocket" (dict "port" "http") -}}
{{- else -}}
{{- $probe = dict "httpGet" (dict "path" $spec "port" "http") -}}
{{- end -}}
{{- end -}}
{{- else if kindIs "map" $spec -}}
{{- $probe = deepCopy $spec -}}
{{- if hasKey $probe "path" -}}
{{- $_ := set $probe "httpGet" (dict "path" $probe.path "port" ($probe.port | default "http")) -}}
{{- $_ := unset $probe "path" -}}
{{- $_ := unset $probe "port" -}}
{{- end -}}
{{- end -}}
{{- if $probe -}}
{{- $merged := deepCopy (index $timing $kind) -}}
{{- $_ := include "papita.util.merge" (dict "dst" $merged "src" $probe) -}}
{{- $_ := set $out (printf "%sProbe" $kind) $merged -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- if $out -}}
{{- toYaml $out -}}
{{- end -}}
{{- end -}}

{{/*
Hardened pod spec shared by Deployments, Jobs and CronJobs.
Call with: (dict "root" $ "v" $values "c" $component ["restartPolicy" "Never"]).
*/}}
{{- define "papita.podSpec" -}}
{{- $root := .root -}}
{{- $v := .v -}}
{{- $c := .c -}}
{{- include "papita.validate.resources" (dict "c" $c) -}}
{{- include "papita.validate.extraVolumes" (dict "c" $c) -}}
{{- include "papita.validate.configKeys" (dict "c" $c) -}}
{{- $sa := "" -}}
{{- if $c.serviceAccount.create -}}
{{- $sa = $c.serviceAccount.name | default $c._full -}}
{{- else if $c.serviceAccount.name -}}
{{- $sa = $c.serviceAccount.name -}}
{{- end -}}
{{- /* ports */ -}}
{{- $ports := list -}}
{{- if $c.port -}}
{{- $ports = append $ports (dict "name" "http" "containerPort" (int $c.port) "protocol" "TCP") -}}
{{- end -}}
{{- if and $c.metrics.enabled (ne (int $c.metrics.port) (int $c.port)) -}}
{{- $ports = append $ports (dict "name" "metrics" "containerPort" (int $c.metrics.port) "protocol" "TCP") -}}
{{- end -}}
{{- /* env: jobs inline config because hook Jobs can run before the component ConfigMap exists */ -}}
{{- $envMap := dict -}}
{{- if $c._job -}}
{{- $_ := include "papita.util.merge" (dict "dst" $envMap "src" ($c.config | default dict)) -}}
{{- end -}}
{{- $_ := include "papita.util.merge" (dict "dst" $envMap "src" ($c.env | default dict)) -}}
{{- $envFrom := list -}}
{{- if and $c.config (not $c._job) -}}
{{- $envFrom = append $envFrom (dict "configMapRef" (dict "name" $c._full)) -}}
{{- end -}}
{{- range $c.envFromConfigMaps -}}
{{- $envFrom = append $envFrom (dict "configMapRef" (dict "name" .)) -}}
{{- end -}}
{{- range $c.envFromSecrets -}}
{{- $envFrom = append $envFrom (dict "secretRef" (dict "name" (include "papita.secretName" (dict "root" $root "v" $v "name" . "path" $c._path)))) -}}
{{- end -}}
{{- /* volumes: /tmp is always mounted so readOnlyRootFilesystem works for every image */ -}}
{{- $mounts := list (dict "name" "tmp" "mountPath" "/tmp") -}}
{{- $volumes := list (dict "name" "tmp" "emptyDir" (dict "sizeLimit" $c._tmpSizeLimit)) -}}
{{- range $vname := keys ($c.extraEmptyDirs | default dict) | sortAlpha -}}
{{- $ed := index $c.extraEmptyDirs $vname -}}
{{- if not $ed.mountPath -}}
{{- fail (printf "papita: %s.extraEmptyDirs.%s.mountPath is required" $c._path $vname) -}}
{{- end -}}
{{- $mounts = append $mounts (dict "name" $vname "mountPath" $ed.mountPath) -}}
{{- $volumes = append $volumes (dict "name" $vname "emptyDir" (dict "sizeLimit" ($ed.sizeLimit | default $c._tmpSizeLimit))) -}}
{{- end -}}
{{- if $c.persistence.enabled -}}
{{- $_ := include "papita.persistence.storageClass" (dict "v" $v "c" $c) -}}
{{- if not $c.persistence.mountPath -}}
{{- fail (printf "papita: %s.persistence.mountPath is required when persistence is enabled" $c._path) -}}
{{- end -}}
{{- $mounts = append $mounts (dict "name" "data" "mountPath" $c.persistence.mountPath) -}}
{{- $volumes = append $volumes (dict "name" "data" "persistentVolumeClaim" (dict "claimName" (printf "%s-data" $c._full))) -}}
{{- end -}}
{{- $mounts = concat $mounts ($c.extraVolumeMounts | default list) -}}
{{- $volumes = concat $volumes ($c.extraVolumes | default list) -}}
{{- /* topology spread */ -}}
{{- $spread := list -}}
{{- if $c.topologySpread.enabled -}}
{{- $spread = append $spread (dict
  "maxSkew" (int $c.topologySpread.maxSkew)
  "topologyKey" $c.topologySpread.topologyKey
  "whenUnsatisfiable" $c.topologySpread.whenUnsatisfiable
  "labelSelector" (dict "matchLabels" (include "papita.selectorLabels" (dict "root" $root "name" $c._name) | fromYaml))) -}}
{{- end -}}
{{- with $sa }}
serviceAccountName: {{ . | quote }}
{{- end }}
automountServiceAccountToken: {{ eq (toString $c._automount) "true" }}
enableServiceLinks: false
terminationGracePeriodSeconds: {{ int $c.terminationGracePeriodSeconds }}
{{- with .restartPolicy }}
restartPolicy: {{ . | quote }}
{{- end }}
securityContext:
  {{- toYaml $c._pod | nindent 2 }}
{{- with $v.imagePullSecrets }}
imagePullSecrets:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with $c.priorityClassName }}
priorityClassName: {{ . | quote }}
{{- end }}
{{- with $c.nodeSelector }}
nodeSelector:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with $c.tolerations }}
tolerations:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with $c.affinity }}
affinity:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with $spread }}
topologySpreadConstraints:
  {{- toYaml . | nindent 2 }}
{{- end }}
containers:
  - name: {{ $c._name | quote }}
    image: {{ include "papita.image" (dict "v" $v "c" $c) | quote }}
    imagePullPolicy: {{ $c.image.pullPolicy | default $v.image.pullPolicy | quote }}
    {{- with $c.command }}
    command:
      {{- toYaml . | nindent 6 }}
    {{- end }}
    {{- with $c.args }}
    args:
      {{- toYaml . | nindent 6 }}
    {{- end }}
    {{- with $ports }}
    ports:
      {{- toYaml . | nindent 6 }}
    {{- end }}
    {{- with $envFrom }}
    envFrom:
      {{- toYaml . | nindent 6 }}
    {{- end }}
    {{- with (include "papita.env" (dict "env" $envMap)) }}
    env:
      {{- . | nindent 6 }}
    {{- end }}
    securityContext:
      {{- toYaml $c._container | nindent 6 }}
    {{- with (include "papita.probes" (dict "c" $c)) }}
    {{- . | nindent 4 }}
    {{- end }}
    {{- with $c.lifecycle }}
    lifecycle:
      {{- toYaml . | nindent 6 }}
    {{- end }}
    resources:
      {{- toYaml $c.resources | nindent 6 }}
    volumeMounts:
      {{- toYaml $mounts | nindent 6 }}
volumes:
  {{- toYaml $volumes | nindent 2 }}
{{- end -}}
