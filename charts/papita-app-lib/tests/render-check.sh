#!/usr/bin/env bash
# Offline render checks for papita-app-lib, driven through the example application chart.
#
# Templates every overlay (dev, preprod, prod) and asserts that every pod is hardened, every
# workload has its own NetworkPolicy next to the release default-deny, pre-sync hooks are ordered
# (ExternalSecrets and the Job's NetworkPolicy before the Job), RBAC stays namespaced and minimal,
# the ingress carries its source allowlist, and no image is :latest.
# Then asserts that rendering FAILS for unsafe values (latest tag, missing resources, persistence
# without a StorageClass, global or unannounced production opt-outs, hostPath volumes, YAML injection
# through newlines in emitted scalars, ...), both in the library (schema validation skipped) and in
# the example chart's values.schema.json.
#
# Needs helm (v3.16+ for --skip-schema-validation) and mikefarah yq v4. Never talks to a cluster or
# the network: the charts are copied to a temp dir and the file:// dependency is vendored with
# --skip-refresh.
#
# Usage: charts/papita-app-lib/tests/render-check.sh   (EXAMPLE_CHART=<dir> to test another app chart)
set -euo pipefail

LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EXAMPLE_SRC="${EXAMPLE_CHART:-$(dirname "$LIB_DIR")/papita-app-example}"
RELEASE="example"
NAMESPACE="example"
FULLNAME="$RELEASE-papita-app-example"
WORKLOAD_KINDS='.kind == "Deployment" or .kind == "StatefulSet" or .kind == "DaemonSet" or .kind == "Job" or .kind == "CronJob"'
PRE_HOOK='(.metadata.annotations["helm.sh/hook"] == "pre-install,pre-upgrade" or .metadata.annotations["argocd.argoproj.io/hook"] == "PreSync")'
HOOK_WEIGHT='(.metadata.annotations["helm.sh/hook-weight"] // .metadata.annotations["argocd.argoproj.io/sync-wave"] // "")'

PASSED=0
FAILED=0

pass() {
  PASSED=$((PASSED + 1))
  printf '  ok    %s\n' "$1"
}

fail() {
  FAILED=$((FAILED + 1))
  printf '  FAIL  %s\n' "$1" >&2
  if [ -n "${2:-}" ]; then
    printf '%s\n' "$2" | sed 's/^/        /' >&2
  fi
}

# check <description> <violations>: passes when the violation list is empty.
check() {
  if [ -z "$2" ]; then pass "$1"; else fail "$1" "$2"; fi
}

require_tool() {
  if ! command -v "$1" >/dev/null 2>&1; then
    printf 'render-check: %s is required\n' "$1" >&2
    exit 2
  fi
}

require_tool helm
require_tool yq
if ! yq --version 2>&1 | grep -q 'mikefarah'; then
  printf 'render-check: yq must be mikefarah/yq v4\n' >&2
  exit 2
fi

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/charts"
cp -R "$LIB_DIR" "$WORK/charts/papita-app-lib"
cp -R "$EXAMPLE_SRC" "$WORK/charts/papita-app-example"
APP="$WORK/charts/papita-app-example"
rm -rf "$APP/charts" "$APP/Chart.lock"

# Test-only template: exposes "papita.notes" (helm template never renders NOTES.txt).
cat >"$APP/templates/zz-render-check-notes.yaml" <<'EOF'
{{- if .Values.renderCheckNotes }}
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: render-check-notes
data:
  notes: {{ include "papita.notes" . | quote }}
{{- end }}
EOF
# The strict schema rejects unknown keys, so declare the test-only toggle in the temp copy.
if [ -f "$APP/values.schema.json" ]; then
  yq -i -p json -o json '.properties.renderCheckNotes = {"type": "boolean"}' "$APP/values.schema.json"
fi

helm dependency update --skip-refresh "$APP" >/dev/null

# render <out-file> <overlay-file> [helm args...]
render() {
  local out="$1" overlay="$2"
  shift 2
  helm template "$RELEASE" "$APP" --namespace "$NAMESPACE" \
    -f "$APP/values.yaml" -f "$APP/$overlay" "$@" >"$out"
}

# notes_of <rendered file>: the NOTES text exposed by the test-only template.
notes_of() {
  yq -N 'select(.metadata.name == "render-check-notes") | .data.notes' "$1"
}

# Per-workload hardening checks. yq re-evaluates select() across every document when its condition
# uses a bound variable, so each check is an if/then/else collected into an array instead.
POD_CHECKS="$(
  cat <<'EOF'
(.kind + "/" + .metadata.name) as $id
| (.spec.jobTemplate.spec.template.spec // .spec.template.spec) as $pod
| [
    (if $pod.securityContext.runAsNonRoot != true then $id + ": pod runAsNonRoot is not true" else null end),
    (if $pod.securityContext.runAsUser != 10001 then $id + ": pod runAsUser is not 10001" else null end),
    (if $pod.securityContext.runAsGroup != 10001 then $id + ": pod runAsGroup is not 10001" else null end),
    (if $pod.securityContext.fsGroup == null then $id + ": pod fsGroup is missing" else null end),
    (if $pod.securityContext.seccompProfile.type != "RuntimeDefault" then $id + ": seccompProfile is not RuntimeDefault" else null end),
    (if $pod.securityContext.sysctls != null then $id + ": pod sets sysctls" else null end),
    (if $pod.securityContext.appArmorProfile != null and $pod.securityContext.appArmorProfile.type != "RuntimeDefault" then $id + ": pod appArmorProfile is not RuntimeDefault" else null end),
    (if $pod.securityContext.seLinuxOptions != null then $id + ": pod sets seLinuxOptions" else null end),
    (if $pod.securityContext.windowsOptions.hostProcess == true then $id + ": pod is a Windows HostProcess pod" else null end),
    (if $pod.automountServiceAccountToken != false then $id + ": automountServiceAccountToken is not false" else null end),
    (if $pod.enableServiceLinks != false then $id + ": enableServiceLinks is not false" else null end),
    (if $pod.terminationGracePeriodSeconds == null then $id + ": terminationGracePeriodSeconds is missing" else null end),
    (if $pod.hostNetwork == true or $pod.hostPID == true or $pod.hostIPC == true then $id + ": pod shares a host namespace" else null end),
    (if ([($pod.volumes // [])[] | select(.name == "tmp" and .emptyDir.sizeLimit != null)] | length) == 0 then $id + ": no /tmp emptyDir volume with sizeLimit" else null end),
    (if ([($pod.volumes // [])[] | keys | .[] | select(. != "name" and . != "emptyDir" and . != "configMap" and . != "secret" and . != "projected" and . != "downwardAPI" and . != "csi" and . != "ephemeral" and . != "persistentVolumeClaim")] | length) > 0 then $id + ": volume type outside the allowlist (hostPath, nfs, ...)" else null end),
    (if ([($pod.volumes // [])[] | (.projected.sources // [])[] | select(.serviceAccountToken != null)] | length) > 0 then $id + ": projected serviceAccountToken volume" else null end),
    (((($pod.containers // []) + ($pod.initContainers // []))[]) as $ctr
      | ($id + "[" + $ctr.name + "]") as $cid
      | [
          (if $ctr.securityContext.readOnlyRootFilesystem != true then $cid + ": readOnlyRootFilesystem is not true" else null end),
          (if $ctr.securityContext.allowPrivilegeEscalation != false then $cid + ": allowPrivilegeEscalation is not false" else null end),
          (if $ctr.securityContext.privileged == true then $cid + ": privileged" else null end),
          (if (($ctr.securityContext.capabilities.add // []) | length) > 0 then $cid + ": capabilities.add is set" else null end),
          (if $ctr.securityContext.runAsUser == 0 or $ctr.securityContext.runAsGroup == 0 then $cid + ": runs as UID or GID 0" else null end),
          (if $ctr.securityContext.runAsNonRoot == false then $cid + ": runAsNonRoot is false" else null end),
          (if $ctr.securityContext.seccompProfile != null and $ctr.securityContext.seccompProfile.type != "RuntimeDefault" then $cid + ": container seccompProfile is not RuntimeDefault" else null end),
          (if $ctr.securityContext.appArmorProfile != null and $ctr.securityContext.appArmorProfile.type != "RuntimeDefault" then $cid + ": container appArmorProfile is not RuntimeDefault" else null end),
          (if $ctr.securityContext.seLinuxOptions != null then $cid + ": container sets seLinuxOptions" else null end),
          (if $ctr.securityContext.windowsOptions.hostProcess == true then $cid + ": Windows HostProcess container" else null end),
          (if $ctr.securityContext.procMount != null and $ctr.securityContext.procMount != "Default" then $cid + ": procMount is not Default" else null end),
          (if ([($ctr.securityContext.capabilities.drop // [])[] | select(. == "ALL")] | length) == 0 then $cid + ": capabilities.drop lacks ALL" else null end),
          (if ([($ctr.volumeMounts // [])[] | select(.mountPath == "/tmp")] | length) == 0 then $cid + ": /tmp is not mounted" else null end),
          (if $ctr.resources.requests.cpu == null or $ctr.resources.requests.memory == null or $ctr.resources.limits.memory == null then $cid + ": resources incomplete" else null end),
          (if ($ctr.image | test(":latest(@|$)")) then $cid + ": image uses :latest" else null end),
          (if ($ctr.image | test("@sha256:[a-f0-9]{64}$")) | not then $cid + ": image is not digest-pinned" else null end)
        ]
      | .[])
  ]
| .[]
| select(. != null)
EOF
)"

# One line per hardening violation in a rendered manifest stream.
pod_violations() {
  yq -N "select($WORKLOAD_KINDS) | $POD_CHECKS" "$1"
}

# Components of every workload that has no NetworkPolicy selecting exactly that component.
missing_networkpolicies() {
  local file="$1" workloads policies
  workloads="$(yq -N "select($WORKLOAD_KINDS) | (.spec.jobTemplate.spec.template.metadata.labels // .spec.template.metadata.labels)[\"app.kubernetes.io/component\"]" "$file" | sort -u)"
  policies="$(yq -N 'select(.kind == "NetworkPolicy") | select((.spec.policyTypes | contains(["Ingress", "Egress"]))) | .spec.podSelector.matchLabels["app.kubernetes.io/component"] // "release"' "$file" | sort -u)"
  comm -23 <(printf '%s\n' "$workloads") <(printf '%s\n' "$policies")
}

# Pre-sync hook ordering: every pre hook Job runs after (weight > -10) its own NetworkPolicy and the
# ExternalSecrets behind its envFrom Secrets, which must both be pre hooks at weight -10.
pre_hook_violations() {
  local file="$1" job comp weight secret es
  while IFS=$'\t' read -r job comp weight; do
    [ -n "$job" ] || continue
    if ! [ "$weight" -gt -10 ] 2>/dev/null; then
      printf '%s: hook weight %s is not > -10\n' "$job" "$weight"
    fi
    if [ "$(COMP="$comp" yq -N "select(.kind == \"NetworkPolicy\" and .spec.podSelector.matchLabels[\"app.kubernetes.io/component\"] == strenv(COMP)) | select($PRE_HOOK) | $HOOK_WEIGHT" "$file")" != "-10" ]; then
      printf '%s: its NetworkPolicy is not a pre-sync hook at weight -10\n' "$job"
    fi
    while IFS= read -r secret; do
      [ -n "$secret" ] || continue
      es="$(SECRET="$secret" yq -N 'select(.kind == "ExternalSecret" and .spec.target.name == strenv(SECRET)) | .metadata.name' "$file")"
      if [ -n "$es" ] && [ "$(SECRET="$secret" yq -N "select(.kind == \"ExternalSecret\" and .spec.target.name == strenv(SECRET)) | select($PRE_HOOK) | $HOOK_WEIGHT" "$file")" != "-10" ]; then
        printf '%s: ExternalSecret %s is not a pre-sync hook at weight -10\n' "$job" "$es"
      fi
    done < <(JOB="$job" yq -N 'select(.kind == "Job" and .metadata.name == strenv(JOB)) | .spec.template.spec.containers[].envFrom[]? | select(.secretRef) | .secretRef.name' "$file")
  done < <(yq -N "select(.kind == \"Job\") | select($PRE_HOOK) | [.metadata.name, .spec.template.metadata.labels[\"app.kubernetes.io/component\"], $HOOK_WEIGHT] | @tsv" "$file")
}

# RBAC stays namespaced and minimal: no cluster-scoped objects, no wildcards, no Secret reads, exec,
# attach, Job creation or Deployment patch/update (pod template edits) by default, and
# Deployment-scale/proxy writes limited by resourceNames.
rbac_violations() {
  yq -N 'select(.kind == "ClusterRole" or .kind == "ClusterRoleBinding") | .kind + "/" + .metadata.name + ": cluster-scoped RBAC"' "$1"
  yq -N 'select(.kind == "Role") | select(.rules | any_c((.resources | any_c(. == "deployments")) and (.verbs | any_c(. == "patch" or . == "update")))) | .metadata.name + ": grants Deployment patch/update (pod template edits)"' "$1"
  yq -N 'select(.kind == "Role") | select(.rules | any_c(((.apiGroups // []) + (.resources // []) + (.verbs // [])) | any_c(test("[*]")))) | .metadata.name + ": wildcard rule"' "$1"
  yq -N 'select(.kind == "Role") | select(.rules | any_c(.resources | any_c(. == "secrets" or . == "pods/exec" or . == "pods/attach"))) | .metadata.name + ": grants secrets, pods/exec or pods/attach"' "$1"
  yq -N 'select(.kind == "Role") | select(.rules | any_c((.resources | any_c(. == "jobs" or . == "cronjobs")) and (.verbs | any_c(. == "create")))) | .metadata.name + ": grants Job/CronJob create"' "$1"
  yq -N 'select(.kind == "Role") | select(.rules | any_c((.resources | any_c(. == "deployments" or . == "deployments/scale")) and (.verbs | any_c(. == "patch" or . == "update")) and .resourceNames == null)) | .metadata.name + ": Deployment writes without resourceNames"' "$1"
  yq -N 'select(.kind == "Role") | select(.rules | any_c((.resources | any_c(. == "services/proxy")) and .resourceNames == null)) | .metadata.name + ": services/proxy without resourceNames"' "$1"
}

# ExternalSecret spec: ESO v1, a named store of a known kind, a release-prefixed target named like the
# object, a refresh interval and something to fetch.
ES_CHECKS="$(
  cat <<'EOF'
.metadata.name as $n
| [
    (if .apiVersion != "external-secrets.io/v1" then $n + ": apiVersion is not external-secrets.io/v1" else null end),
    (if (.spec.secretStoreRef.name // "") == "" then $n + ": secretStoreRef.name is empty" else null end),
    (if .spec.secretStoreRef.kind != "ClusterSecretStore" and .spec.secretStoreRef.kind != "SecretStore" then $n + ": unknown secretStoreRef.kind" else null end),
    (if .spec.target.name != $n then $n + ": target.name differs from metadata.name" else null end),
    (if (.spec.target.name | test("^" + strenv(RELEASE_PREFIX))) | not then $n + ": target name is not release-prefixed" else null end),
    (if (.spec.refreshInterval // "") == "" then $n + ": refreshInterval is empty" else null end),
    (if .spec.dataFrom == null and .spec.data == null then $n + ": neither dataFrom nor data" else null end)
  ]
| .[]
| select(. != null)
EOF
)"

externalsecret_violations() {
  RELEASE_PREFIX="$RELEASE-" yq -N "select(.kind == \"ExternalSecret\") | $ES_CHECKS" "$1"
}

# Every PDB leaves room for an eviction, and every HPA has 1 <= minReplicas <= maxReplicas.
disruption_violations() {
  local file="$1" name min max replicas
  yq -N 'select(.kind == "HorizontalPodAutoscaler") | select(.spec.minReplicas < 1 or .spec.maxReplicas < .spec.minReplicas) | .metadata.name + ": invalid HPA replica bounds"' "$file"
  yq -N 'select(.kind == "PodDisruptionBudget") | select(.spec.maxUnavailable == 0 or .spec.maxUnavailable == "0%" or .spec.minAvailable == "100%") | .metadata.name + ": PDB blocks every eviction"' "$file"
  while IFS=$'\t' read -r name min; do
    [ -n "$name" ] || continue
    max="$(NAME="$name" yq -N 'select(.kind == "HorizontalPodAutoscaler" and .spec.scaleTargetRef.name == strenv(NAME)) | .spec.minReplicas' "$file")"
    replicas="${max:-$(NAME="$name" yq -N 'select(.kind == "Deployment" and .metadata.name == strenv(NAME)) | .spec.replicas' "$file")}"
    if [ -n "$replicas" ] && [ "$min" -ge "$replicas" ]; then
      printf '%s: PDB minAvailable %s >= %s replicas\n' "$name" "$min" "$replicas"
    fi
  done < <(yq -N 'select(.kind == "PodDisruptionBudget" and (.spec.minAvailable | tag) == "!!int") | [.metadata.name, .spec.minAvailable] | @tsv' "$file")
}

check_overlay() {
  local env="$1" overlay="$2" out="$WORK/render-$1.yaml" missing count
  printf '%s overlay (%s)\n' "$env" "$overlay"
  if ! helm lint --strict "$APP" -f "$APP/values.yaml" -f "$APP/$overlay" >"$WORK/lint-$env.txt" 2>&1; then
    fail "$env: helm lint --strict" "$(cat "$WORK/lint-$env.txt")"
    return
  fi
  pass "$env: helm lint --strict"
  if ! render "$out" "$overlay" 2>"$WORK/render-$env.err"; then
    fail "$env: helm template" "$(cat "$WORK/render-$env.err")"
    return
  fi
  pass "$env: helm template"

  count="$(yq -N "select($WORKLOAD_KINDS) | .kind" "$out" | wc -l | tr -d ' ')"
  if [ "$count" -ge 5 ]; then pass "$env: $count workloads rendered"; else fail "$env: expected >= 5 workloads, got $count"; fi

  check "$env: every pod spec is hardened" "$(pod_violations "$out")"

  if [ "$(yq -N 'select(.kind == "NetworkPolicy" and .spec.podSelector.matchLabels["app.kubernetes.io/component"] == null and (.spec.policyTypes | contains(["Ingress", "Egress"])) and .spec.ingress == null and .spec.egress == null) | .metadata.name' "$out" | wc -l | tr -d ' ')" = "1" ]; then
    pass "$env: release default-deny NetworkPolicy (ingress + egress)"
  else
    fail "$env: release default-deny NetworkPolicy missing"
  fi
  missing="$(missing_networkpolicies "$out")"
  if [ -z "$missing" ]; then pass "$env: a NetworkPolicy per component"; else fail "$env: components without a NetworkPolicy" "$missing"; fi

  if grep -Eq '^[[:space:]]*image:[[:space:]]*"?[^"[:space:]]*:latest("|@|$)' "$out"; then
    fail "$env: :latest image found" "$(grep -En 'image:.*:latest' "$out")"
  else
    pass "$env: no :latest images"
  fi

  check "$env: every object carries papita.io/client" "$(yq -N 'select(.metadata.labels != null and .metadata.labels["papita.io/client"] != "tenant-a") | .kind + "/" + .metadata.name' "$out")"
  check "$env: ServiceAccounts do not automount tokens" "$(yq -N 'select(.kind == "ServiceAccount" and .automountServiceAccountToken != false) | .metadata.name' "$out")"
  check "$env: Services are ClusterIP" "$(yq -N 'select(.kind == "Service" and .spec.type != "ClusterIP") | .metadata.name + ": " + .spec.type' "$out")"
  check "$env: /metrics is not routed by ingress" "$(yq -N 'select(.kind == "Ingress") | .spec.rules[].http.paths[] | select(.path | test("^/metrics")) | .path' "$out")"
  check "$env: every Ingress is nginx with a source allowlist" "$(yq -N 'select(.kind == "Ingress") | select(.spec.ingressClassName != "nginx" or (.metadata.annotations["nginx.ingress.kubernetes.io/whitelist-source-range"] // "") == "") | .metadata.name' "$out")"

  if [ "$(yq -N "select(.kind == \"Job\" and .metadata.name == \"$FULLNAME-migrate\") | select($PRE_HOOK) | select(.spec.ttlSecondsAfterFinished != null) | .metadata.name" "$out")" = "$FULLNAME-migrate" ]; then
    pass "$env: migration Job is a pre-install/PreSync hook with ttlSecondsAfterFinished"
  else
    fail "$env: migration Job is not a pre-install,pre-upgrade or PreSync hook with a TTL"
  fi
  check "$env: pre-sync ExternalSecrets and NetworkPolicy run before the hook Job" "$(pre_hook_violations "$out")"
  check "$env: RBAC is namespaced, wildcard-free, without secrets/exec/job create/deployment patch, writes by resourceNames" "$(rbac_violations "$out")"
  check "$env: ExternalSecret spec" "$(externalsecret_violations "$out")"
  check "$env: PDBs allow evictions and HPA bounds are sane" "$(disruption_violations "$out")"
}

# expect_fail <description> <stderr regex> <overlay> [helm args...]
# Library checks: schema validation is skipped so the library's own error is what gets matched.
expect_fail() {
  local desc="$1" pattern="$2" overlay="$3" err="$WORK/expect-fail.err"
  shift 3
  if render "$WORK/expect-fail.yaml" "$overlay" --skip-schema-validation "$@" 2>"$err"; then
    fail "fails: $desc" "render succeeded"
  elif grep -Eq "$pattern" "$err"; then
    pass "fails: $desc"
  else
    fail "fails: $desc" "unexpected error: $(cat "$err")"
  fi
}

# expect_schema_fail <description> <stderr regex> <overlay> [helm args...]: the app chart's schema rejects it.
expect_schema_fail() {
  local desc="$1" pattern="$2" overlay="$3" err="$WORK/expect-fail.err"
  shift 3
  if render "$WORK/expect-fail.yaml" "$overlay" "$@" 2>"$err"; then
    fail "schema rejects: $desc" "render succeeded"
  elif grep -q "values don't meet the specifications of the schema" "$err" && grep -Eq "$pattern" "$err"; then
    pass "schema rejects: $desc"
  else
    fail "schema rejects: $desc" "unexpected error: $(cat "$err")"
  fi
}

check_overlay dev values.yaml
check_overlay preprod values.preprod.yaml
check_overlay prod values.prod.yaml

printf 'negative renders (library)\n'
expect_fail "component image tag latest" 'components\.api\.image\.tag is "latest"' values.yaml --set components.api.image.tag=latest
expect_fail "global image tag latest" 'image\.tag is "latest"' values.yaml --set image.tag=latest
expect_fail "image without digest or tag" 'components\.web\.image has no digest or tag' values.yaml --set components.web.image.digest=null
expect_fail "malformed image digest" 'components\.api\.image\.digest must look like sha256' values.yaml --set components.api.image.digest=sha256:xyz
expect_fail "missing resources" 'components\.api\.resources must set' values.yaml --set components.api.resources=null
expect_fail "missing memory limit" 'components\.worker\.resources must set' values.yaml --set components.worker.resources.limits=null
expect_fail "persistence without storageClass" 'persistence\.storageClass' values.yaml --set components.worker.persistence.enabled=true --set components.worker.persistence.mountPath=/data
expect_fail "global readOnlyRootFilesystem opt-out" 'global security opt-out' values.yaml --set security.containerSecurityContext.readOnlyRootFilesystem=false
expect_fail "global runAsNonRoot opt-out" 'global security opt-out' values.yaml --set security.podSecurityContext.runAsNonRoot=false
expect_fail "global token automount" 'global security opt-out' values.yaml --set security.automountServiceAccountToken=true
expect_fail "global sysctls" 'security\.podSecurityContext\.sysctls=.*global security opt-out' values.yaml --set 'security.podSecurityContext.sysctls[0].name=net.ipv4.ip_unprivileged_port_start' --set-string 'security.podSecurityContext.sysctls[0].value=0'
expect_fail "disabling /tmp emptyDir" 'tmpEmptyDir cannot be disabled' values.yaml --set security.tmpEmptyDir=false
expect_fail "production opt-out without allowInsecure" 'production render with security opt-outs' values.prod.yaml --set components.web.securityContext.readOnlyRootFilesystem=false
expect_fail "production NetworkPolicy disabled" 'networkPolicy\.enabled=false' values.prod.yaml --set networkPolicy.enabled=false
expect_fail "production AppArmor Unconfined (container)" 'production render.*components\.web\.securityContext\.appArmorProfile\.type=Unconfined' values.prod.yaml --set components.web.securityContext.appArmorProfile.type=Unconfined
expect_fail "production AppArmor Unconfined (pod)" 'production render.*components\.web\.podSecurityContext\.appArmorProfile\.type=Unconfined' values.prod.yaml --set components.web.podSecurityContext.appArmorProfile.type=Unconfined
expect_fail "production legacy AppArmor annotation" 'production render.*podAnnotations\.container\.apparmor\.security\.beta\.kubernetes\.io/web=unconfined' values.prod.yaml --set 'components.web.podAnnotations.container\.apparmor\.security\.beta\.kubernetes\.io/web=unconfined'
expect_fail "production SELinux spc_t" 'production render.*seLinuxOptions\.type=spc_t' values.prod.yaml --set components.web.podSecurityContext.seLinuxOptions.type=spc_t
expect_fail "production sysctls" 'production render.*components\.web\.podSecurityContext\.sysctls=' values.prod.yaml --set 'components.web.podSecurityContext.sysctls[0].name=net.ipv4.ip_unprivileged_port_start' --set-string 'components.web.podSecurityContext.sysctls[0].value=0'
expect_fail "production procMount Unmasked" 'production render.*components\.web\.securityContext\.procMount=Unmasked' values.prod.yaml --set components.web.securityContext.procMount=Unmasked
expect_fail "production Service type LoadBalancer" 'production render.*components\.web\.service\.type=LoadBalancer' values.prod.yaml --set components.web.service.type=LoadBalancer
expect_fail "production ingress without allowedSourceRanges" 'production render.*ingress\.allowedSourceRanges=\[\]' values.prod.yaml --set-json 'ingress.allowedSourceRanges=[]'
expect_fail "production operator Secret reads" 'production render.*access\.rbac\.allowSecrets=true' values.prod.yaml --set access.rbac.enabled=true --set access.rbac.allowSecrets=true
expect_fail "production operator exec/attach" 'production render.*access\.rbac\.allowExec=true' values.prod.yaml --set access.rbac.enabled=true --set access.rbac.allowExec=true
expect_fail "production operator Job create" 'production render.*access\.rbac\.allowJobCreate=true' values.prod.yaml --set access.rbac.enabled=true --set access.rbac.allowJobCreate=true
expect_fail "production operator Deployment patch" 'production render.*access\.rbac\.allowDeploymentPatch=true' values.prod.yaml --set access.rbac.enabled=true --set access.rbac.allowDeploymentPatch=true
expect_fail "production privileged container" 'production render.*components\.web\.securityContext\.privileged=true' values.prod.yaml --set components.web.securityContext.privileged=true
expect_fail "production capabilities.add" 'production render.*components\.web\.securityContext\.capabilities\.add=\["NET_ADMIN"\]' values.prod.yaml --set 'components.web.securityContext.capabilities.add={NET_ADMIN}'
expect_fail "production token automount" 'production render.*components\.web\.automountServiceAccountToken=true' values.prod.yaml --set components.web.automountServiceAccountToken=true
expect_fail "production container runAsUser 0" 'production render.*components\.web\.securityContext\.runAsUser=0' values.prod.yaml --set components.web.securityContext.runAsUser=0
expect_fail "production pod runAsGroup 0" 'production render.*components\.web\.podSecurityContext\.runAsGroup=0' values.prod.yaml --set components.web.podSecurityContext.runAsGroup=0
expect_fail "production container runAsGroup 0" 'production render.*components\.web\.securityContext\.runAsGroup=0' values.prod.yaml --set components.web.securityContext.runAsGroup=0
expect_fail "production Windows hostProcess (pod)" 'production render.*components\.web\.podSecurityContext\.windowsOptions\.hostProcess=true' values.prod.yaml --set components.web.podSecurityContext.windowsOptions.hostProcess=true
expect_fail "production Windows hostProcess (container)" 'production render.*components\.web\.securityContext\.windowsOptions\.hostProcess=true' values.prod.yaml --set components.web.securityContext.windowsOptions.hostProcess=true
expect_fail "global runAsGroup 0" 'security\.podSecurityContext\.runAsGroup=0 is a global security opt-out' values.yaml --set security.podSecurityContext.runAsGroup=0
expect_fail "production public route without origin verify (required=false)" 'production render.*publicRoute\.originVerify\.required=false' values.prod.yaml --set publicRoute.originVerify.required=false --set publicRoute.originVerify.existingSecret=
expect_fail "production SELinux container_runtime_t (pod)" 'production render.*components\.web\.podSecurityContext\.seLinuxOptions\.type=container_runtime_t' values.prod.yaml --set components.web.podSecurityContext.seLinuxOptions.type=container_runtime_t
expect_fail "production SELinux container_runtime_t (container)" 'production render.*components\.web\.securityContext\.seLinuxOptions\.type=container_runtime_t' values.prod.yaml --set components.web.securityContext.seLinuxOptions.type=container_runtime_t
expect_fail "production SELinux role" 'production render.*components\.web\.securityContext\.seLinuxOptions\.role=system_r' values.prod.yaml --set components.web.securityContext.seLinuxOptions.type=container_t --set components.web.securityContext.seLinuxOptions.role=system_r
expect_fail "production SELinux user" 'production render.*components\.web\.podSecurityContext\.seLinuxOptions\.user=system_u' values.prod.yaml --set components.web.podSecurityContext.seLinuxOptions.user=system_u
expect_fail "production projected serviceAccountToken volume" 'production render.*components\.worker\.extraVolumes\.token\.projected\.serviceAccountToken=true' values.prod.yaml --set 'components.worker.extraVolumes[0].name=token' --set 'components.worker.extraVolumes[0].projected.sources[0].serviceAccountToken.path=token'
expect_fail "production ingress allowedSourceRanges 0.0.0.0/0" 'production render.*ingress\.allowedSourceRanges=0\.0\.0\.0/0' values.prod.yaml --set 'ingress.allowedSourceRanges={192.0.2.0/24,0.0.0.0/0}'
expect_fail "production ingress allowedSourceRanges ::/0" 'production render.*ingress\.allowedSourceRanges=::/0' values.prod.yaml --set 'ingress.allowedSourceRanges={::/0}'
expect_fail "production httpsEgress without exceptCidrs" 'production render.*networkPolicy\.httpsEgress\.exceptCidrs=\[\]' values.prod.yaml --set networkPolicy.httpsEgress.enabled=true --set-json 'networkPolicy.httpsEgress.exceptCidrs=[]' --set-json 'components.worker.networkPolicy.egress=["dns","https"]'
expect_fail "production egressRules 0.0.0.0/0" 'production render.*networkPolicy\.egressRules\.anywhere\.cidrs=0\.0\.0\.0/0' values.prod.yaml --set 'networkPolicy.egressRules.anywhere.cidrs={0.0.0.0/0}' --set 'networkPolicy.egressRules.anywhere.ports={443}' --set-json 'components.worker.networkPolicy.egress=["dns","anywhere"]'
expect_fail "production apiServerCidrs 0.0.0.0/0" 'production render.*networkPolicy\.apiServerCidrs=0\.0\.0\.0/0' values.prod.yaml --set 'networkPolicy.apiServerCidrs={0.0.0.0/0}'
expect_fail "production datastore externalCidr ::/0" 'production render.*datastores\.postgres\.externalCidr=::/0' values.prod.yaml --set 'datastores.postgres.externalCidr=::/0'
expect_fail "production extraIngress with an empty peer" 'production render.*components\.web\.networkPolicy\.extraIngress\[0\]\.from\[0\]=\{\}' values.prod.yaml --set-json 'components.web.networkPolicy.extraIngress=[{"from":[{}],"ports":[{"port":8080}]}]'
expect_fail "production extraIngress without from" 'production render.*components\.web\.networkPolicy\.extraIngress\[0\]\.from=any' values.prod.yaml --set-json 'components.web.networkPolicy.extraIngress=[{"ports":[{"port":8080}]}]'
expect_fail "production extraIngress from an empty namespaceSelector" 'production render.*components\.web\.networkPolicy\.extraIngress\[0\]\.from\[0\]\.namespaceSelector=\{\}' values.prod.yaml --set-json 'components.web.networkPolicy.extraIngress=[{"from":[{"namespaceSelector":{}}]}]'
expect_fail "production extraEgress without to" 'production render.*components\.worker\.networkPolicy\.extraEgress\[0\]\.to=any' values.prod.yaml --set-json 'components.worker.networkPolicy.extraEgress=[{"ports":[{"port":443}]}]'
expect_fail "production extraEgress to 0.0.0.0/0" 'production render.*components\.worker\.networkPolicy\.extraEgress\[0\]\.to\[0\]\.ipBlock\.cidr=0\.0\.0\.0/0' values.prod.yaml --set-json 'components.worker.networkPolicy.extraEgress=[{"to":[{"ipBlock":{"cidr":"0.0.0.0/0"}}]}]'
expect_fail "production metrics proxy RBAC without resourceNames" 'production render.*metricsScrape\.restrictResourceNames=false' values.prod.yaml --set metricsScrape.restrictResourceNames=false
expect_fail "production probe httpGet.host" 'production render.*components\.web\.probes\.readiness\.httpGet\.host=192\.0\.2\.40' values.prod.yaml --set components.web.probes.readiness.httpGet.path=/health/ready --set components.web.probes.readiness.httpGet.port=http --set components.web.probes.readiness.httpGet.host=192.0.2.40
expect_fail "production lifecycle tcpSocket.host" 'production render.*components\.web\.lifecycle\.preStop\.tcpSocket\.host=192\.0\.2\.41' values.prod.yaml --set components.web.lifecycle.preStop.tcpSocket.port=8080 --set components.web.lifecycle.preStop.tcpSocket.host=192.0.2.41
expect_fail "environment production turns on the production gate" 'production render.*components\.web\.securityContext\.privileged=true' values.prod.yaml --set environment=production --set components.web.securityContext.privileged=true
expect_fail "unknown environment prod-eu" 'environment="prod-eu" is not recognised' values.prod.yaml --set environment=prod-eu
expect_fail "unknown environment prd" 'environment="prd" is not recognised' values.prod.yaml --set environment=prd
expect_fail "job serviceAccount.create" 'jobs\.migrate\.serviceAccount is not allowed' values.yaml --set jobs.migrate.serviceAccount.create=true
expect_fail "job serviceAccount.name" 'jobs\.migrate\.serviceAccount is not allowed' values.yaml --set jobs.migrate.serviceAccount.name=default
expect_fail "job persistence" 'jobs\.migrate\.persistence is not allowed' values.yaml --set jobs.migrate.persistence.enabled=true --set jobs.migrate.persistence.mountPath=/data --set persistence.storageClass=example-rwo
expect_fail "job port" 'jobs\.migrate\.port is not allowed' values.yaml --set jobs.migrate.port=8000
expect_fail "job probes" 'jobs\.migrate\.probes is not allowed' values.yaml --set jobs.migrate.probes.enabled=true
expect_fail "job networkPolicy.ingressFrom" 'jobs\.migrate\.networkPolicy\.ingressFrom is not allowed' values.yaml --set 'jobs.migrate.networkPolicy.ingressFrom={release}'
expect_fail "hostPath extraVolume" 'extraVolumes\.host uses volume type "hostPath", which is not allowed' values.yaml --set 'components.worker.extraVolumes[0].name=host' --set 'components.worker.extraVolumes[0].hostPath.path=/var/run'
expect_fail "hostPath extraVolume even with allowInsecure in prod" 'volume type "hostPath", which is not allowed' values.prod.yaml --set security.allowInsecure=true --set 'components.worker.extraVolumes[0].name=host' --set 'components.worker.extraVolumes[0].hostPath.path=/'
expect_fail "nfs extraVolume" 'volume type "nfs", which is not allowed' values.yaml --set 'components.worker.extraVolumes[0].name=share' --set 'components.worker.extraVolumes[0].nfs.server=192.0.2.20' --set 'components.worker.extraVolumes[0].nfs.path=/export'
expect_fail "pre hook Job with a non-hook ExternalSecret" 'jobs\.migrate is a pre-install/PreSync hook but its secret "app-runtime"' values.yaml --set externalSecrets.secrets.app-runtime.asHook=false
expect_fail "pre hook Job with a non-hook ExternalSecret (argocd)" 'jobs\.migrate is a pre-install/PreSync hook' values.preprod.yaml --set externalSecrets.secrets.app-runtime.asHook=false
expect_fail "pre hook Job weight not after the setup hooks" 'jobs\.migrate\.hookWeight must be greater than -10' values.yaml --set jobs.migrate.hookWeight=-10
expect_fail "job hook none" 'jobs\.migrate\.hook must be pre or post' values.yaml --set jobs.migrate.hook=none
expect_fail "ConfigMap key with newline injection" 'components\.api\.config key .* is not a valid ConfigMap key' values.yaml --set-json 'components.api.config={"EVIL\nkind: Secret": "x"}'
expect_fail "allowedSourceRanges with a non-nginx className" 'allowedSourceRanges is enforced through an ingress-nginx annotation' values.yaml --set ingress.className=traefik
expect_fail "PDB minAvailable >= replicas" 'components\.api\.pdb\.minAvailable=1 with 1 replica' values.yaml --set components.api.pdb.enabled=true
expect_fail "PDB maxUnavailable 0" 'components\.web\.pdb\.maxUnavailable=0 would block' values.yaml --set components.web.replicas=2 --set components.web.pdb.maxUnavailable=0
expect_fail "PDB percentage minAvailable with one replica" 'components\.api\.pdb\.minAvailable=50% with 1 replica' values.yaml --set components.api.pdb.enabled=true --set-string 'components.api.pdb.minAvailable=50%'
expect_fail "PDB percentage minAvailable rounding up to the replicas" 'components\.web\.pdb\.minAvailable=70% with 3 replica' values.yaml --set components.web.replicas=3 --set-string 'components.web.pdb.minAvailable=70%'
expect_fail "HPA minReplicas 0" 'components\.api\.hpa\.minReplicas must be >= 1' values.yaml --set components.api.hpa.enabled=true --set components.api.hpa.minReplicas=0 --set components.api.hpa.maxReplicas=0
expect_fail "HPA maxReplicas < minReplicas" 'components\.api\.hpa\.maxReplicas must be >= hpa\.minReplicas' values.yaml --set components.api.hpa.enabled=true --set components.api.hpa.minReplicas=3 --set components.api.hpa.maxReplicas=2
expect_fail "podLabels overriding a selector label" 'components\.web\.podLabels\.app\.kubernetes\.io/component is reserved' values.yaml --set 'components.web.podLabels.app\.kubernetes\.io/component=api'
expect_fail "podLabels overriding the client label" 'components\.web\.podLabels\.papita\.io/client is reserved' values.yaml --set 'components.web.podLabels.papita\.io/client=tenant-b'
expect_fail "unknown envFromSecrets entry" 'components\.worker\.envFromSecrets entry "typo" is not declared' values.yaml --set 'components.worker.envFromSecrets={app-runtime,typo}'
expect_fail "reserved component name" 'component/job name "dns" is reserved' values.yaml --set components.dns.enabled=false
expect_fail "component and job with the same name" '"api" is both a component and a job' values.yaml --set jobs.api.component=api
expect_fail "component name that is not a DNS label" 'must be a lowercase DNS label' values.yaml --set components.Bad_Name.enabled=false
expect_fail "ExternalSecret without store name" 'externalSecrets\.store\.name is required' values.yaml --set externalSecrets.store.name=
expect_fail "public route without origin verify" 'originVerify' values.yaml --set publicRoute.enabled=true --set 'publicRoute.hostnames={app.example.com}'
expect_fail "/metrics on ingress" '/metrics is only reachable' values.yaml --set 'ingress.paths[0].path=/metrics'
expect_fail "unknown egress token" 'unknown entry "internet"' values.yaml --set 'components.worker.networkPolicy.egress={dns,internet}'
expect_fail "cronjob without schedule" 'schedule is required' values.yaml --set components.nightly.schedule=

# YAML injection: a newline in a scalar must never add keys or documents (hostNetwork, ClusterRole...).
HOST_NS_INJECTION='"x\nhostNetwork: true\nhostPID: true"'
CLUSTER_ROLE_INJECTION='"x\n---\napiVersion: rbac.authorization.k8s.io/v1\nkind: ClusterRole\nmetadata:\n  name: injected\nrules: []"'
BINDING_INJECTION='"x\n---\napiVersion: rbac.authorization.k8s.io/v1\nkind: ClusterRoleBinding\nmetadata:\n  name: injected"'
printf 'negative renders (library, YAML injection)\n'
expect_fail "injection: priorityClassName (prod)" 'components\.web\.priorityClassName=.* is not a DNS-1123 subdomain' values.prod.yaml --set-json "components.web.priorityClassName=$HOST_NS_INJECTION"
expect_fail "injection: job priorityClassName" 'jobs\.migrate\.priorityClassName=.* is not a DNS-1123 subdomain' values.yaml --set-json "jobs.migrate.priorityClassName=$HOST_NS_INJECTION"
expect_fail "injection: ingress.className" 'ingress\.className=.* is not a DNS-1123 subdomain' values.yaml --set-json "ingress.className=$CLUSTER_ROLE_INJECTION"
expect_fail "injection: scraper namespace" 'metricsScrape\.scraperServiceAccount\.namespace=.* is not a DNS-1123 label' values.yaml --set-json "metricsScrape.scraperServiceAccount.namespace=$BINDING_INJECTION"
expect_fail "injection: scraper name" 'metricsScrape\.scraperServiceAccount\.name=.* is not a DNS-1123 subdomain' values.yaml --set-json "metricsScrape.scraperServiceAccount.name=$BINDING_INJECTION"
expect_fail "injection: serviceAccount.name" 'components\.api\.serviceAccount\.name=.* is not a DNS-1123 subdomain' values.yaml --set-json "components.api.serviceAccount.name=$HOST_NS_INJECTION"
expect_fail "injection: persistence.storageClass" 'persistence\.storageClass=.* is not a DNS-1123 subdomain' values.yaml --set components.worker.persistence.enabled=true --set components.worker.persistence.mountPath=/data --set-json "persistence.storageClass=$CLUSTER_ROLE_INJECTION"
expect_fail "injection: persistence.size" 'components\.worker\.persistence\.size=.* is not a resource quantity' values.yaml --set components.worker.persistence.enabled=true --set components.worker.persistence.mountPath=/data --set persistence.storageClass=example-rwo --set-json "components.worker.persistence.size=$CLUSTER_ROLE_INJECTION"
expect_fail "injection: component image.pullPolicy" 'components\.web\.image\.pullPolicy=.* must be one of' values.yaml --set-json "components.web.image.pullPolicy=$HOST_NS_INJECTION"
expect_fail "injection: global image.pullPolicy" '[^.]image\.pullPolicy=.* must be one of' values.yaml --set-json "image.pullPolicy=$HOST_NS_INJECTION"
expect_fail "injection: concurrencyPolicy" 'components\.nightly\.concurrencyPolicy=.* must be one of' values.yaml --set-json "components.nightly.concurrencyPolicy=$HOST_NS_INJECTION"
expect_fail "injection: service.type" 'components\.web\.service\.type=.* must be one of' values.yaml --set-json 'components.web.service.type="ClusterIP\nexternalIPs: [192.0.2.50]"'
expect_fail "injection: app.partOf" 'app\.partOf=.* is not a label value' values.yaml --set-json "app.partOf=$CLUSTER_ROLE_INJECTION"
expect_fail "injection: app.clientId" 'app\.clientId=.* is not a label value' values.yaml --set-json "app.clientId=$CLUSTER_ROLE_INJECTION"
expect_fail "injection: app.clientLabelKey" 'app\.clientLabelKey=.* is not a qualified label key' values.yaml --set-json "app.clientLabelKey=$CLUSTER_ROLE_INJECTION"
expect_fail "injection: nameOverride" 'nameOverride=.* is not a DNS-1123 label' values.yaml --set-json "nameOverride=$CLUSTER_ROLE_INJECTION"
expect_fail "injection: fullnameOverride" 'fullnameOverride=.* is not a DNS-1123 label' values.yaml --set-json "fullnameOverride=$CLUSTER_ROLE_INJECTION"
expect_fail "injection: PDB minAvailable" 'components\.web\.pdb\.minAvailable=.* must be a non-negative integer or a percentage' values.yaml --set components.web.replicas=2 --set-json "components.web.pdb.minAvailable=$HOST_NS_INJECTION"

printf 'negative renders (example values.schema.json)\n'
expect_schema_fail "typo key ingress.allowedSourceRange" "additional properties 'allowedSourceRange' not allowed" values.yaml --set 'ingress.allowedSourceRange={192.0.2.0/24}'
expect_schema_fail "unknown root key" "additional properties 'componnets' not allowed" values.yaml --set componnets.api.port=80
expect_schema_fail "unknown component key" "additional properties 'replica' not allowed" values.yaml --set components.web.replica=2
expect_schema_fail "image tag latest" "/components/api/image/tag" values.yaml --set components.api.image.tag=latest
expect_schema_fail "malformed image digest" "does not match pattern" values.yaml --set components.api.image.digest=sha256:xyz
expect_schema_fail "HPA minReplicas 0" "/components/api/hpa/minReplicas" values.yaml --set components.api.hpa.minReplicas=0
expect_schema_fail "injection: priorityClassName (prod)" "/components/web/priorityClassName" values.prod.yaml --set-json "components.web.priorityClassName=$HOST_NS_INJECTION"
expect_schema_fail "injection: ingress.className" "/ingress/className" values.yaml --set-json "ingress.className=$CLUSTER_ROLE_INJECTION"
expect_schema_fail "injection: scraper namespace" "/metricsScrape/scraperServiceAccount/namespace" values.yaml --set-json "metricsScrape.scraperServiceAccount.namespace=$BINDING_INJECTION"
expect_schema_fail "injection: app.clientLabelKey" "/app/clientLabelKey" values.yaml --set-json "app.clientLabelKey=$CLUSTER_ROLE_INJECTION"
expect_schema_fail "PDB minAvailable that is neither an integer nor a percentage" "/components/web/pdb/minAvailable" values.yaml --set-string components.web.pdb.minAvailable=half
expect_schema_fail "pre hook Job weight -10" "/jobs/migrate/hookWeight" values.yaml --set jobs.migrate.hookWeight=-10
expect_schema_fail "unknown access.rbac flag" "additional properties 'allowDeploymentEdit' not allowed" values.yaml --set access.rbac.allowDeploymentEdit=true
expect_schema_fail "unknown environment" "/environment" values.yaml --set environment=prd
expect_schema_fail "job serviceAccount" "additional properties 'serviceAccount' not allowed" values.yaml --set jobs.migrate.serviceAccount.create=true
expect_schema_fail "job persistence" "additional properties 'persistence' not allowed" values.yaml --set jobs.migrate.persistence.enabled=true
expect_schema_fail "job port" "additional properties 'port' not allowed" values.yaml --set jobs.migrate.port=8000
expect_schema_fail "job networkPolicy.ingressFrom" "additional properties 'ingressFrom' not allowed" values.yaml --set 'jobs.migrate.networkPolicy.ingressFrom={release}'

printf 'positive renders\n'
out="$WORK/positive.yaml"

if render "$out" values.yaml --set components.worker.persistence.enabled=true --set components.worker.persistence.mountPath=/data --set persistence.storageClass=example-rwo \
  && [ "$(yq -N 'select(.kind == "PersistentVolumeClaim") | .spec.storageClassName' "$out")" = "example-rwo" ]; then
  pass "persistence renders a PVC with the configured storageClass"
else
  fail "persistence with storageClass"
fi

if render "$out" values.yaml --set components.web.securityContext.readOnlyRootFilesystem=false --set renderCheckNotes=true \
  && [ "$(pod_violations "$out")" = "Deployment/$FULLNAME-web[web]: readOnlyRootFilesystem is not true" ] \
  && notes_of "$out" | grep -q 'components.web.securityContext.readOnlyRootFilesystem=false'; then
  pass "per-component opt-out affects only that component and is announced in NOTES"
else
  fail "per-component opt-out" "$(pod_violations "$out" 2>&1 || true)"
fi

if render "$out" values.prod.yaml --set components.web.securityContext.readOnlyRootFilesystem=false --set security.allowInsecure=true --set renderCheckNotes=true \
  && notes_of "$out" | grep -q 'allowed by security.allowInsecure=true'; then
  pass "production opt-out renders only with security.allowInsecure=true, announced in NOTES"
else
  fail "production allowInsecure opt-out"
fi

if render "$out" values.yaml --set components.web.service.type=LoadBalancer --set renderCheckNotes=true \
  && notes_of "$out" | grep -q 'components.web.service.type=LoadBalancer'; then
  pass "a non-ClusterIP Service renders outside production and is announced in NOTES"
else
  fail "non-ClusterIP Service opt-out"
fi

if render "$out" values.prod.yaml --set 'components.worker.extraVolumes[0].name=settings' --set 'components.worker.extraVolumes[0].configMap.name=example-settings' \
  --set 'components.worker.extraVolumes[1].name=podinfo' --set 'components.worker.extraVolumes[1].projected.sources[0].downwardAPI.items[0].path=labels' \
  --set 'components.worker.extraVolumes[1].projected.sources[0].downwardAPI.items[0].fieldRef.fieldPath=metadata.labels' \
  && [ "$(yq -N "select(.kind == \"Deployment\" and .metadata.name == \"$FULLNAME-worker\") | .spec.template.spec.volumes[].name" "$out" | tr '\n' ' ')" = "tmp settings podinfo " ]; then
  pass "allowlisted extraVolumes (configMap, projected downwardAPI) render in production"
else
  fail "allowlisted extraVolumes"
fi

if render "$out" values.prod.yaml --set 'components.worker.extraVolumes[0].name=token' --set 'components.worker.extraVolumes[0].projected.sources[0].serviceAccountToken.path=token' \
  --set security.allowInsecure=true --set renderCheckNotes=true \
  && notes_of "$out" | grep -q 'allowed by security.allowInsecure=true' \
  && notes_of "$out" | grep -q -- '- components.worker.extraVolumes.token.projected.serviceAccountToken=true' \
  && [ "$(pod_violations "$out")" = "Deployment/$FULLNAME-worker: projected serviceAccountToken volume" ]; then
  pass "a projected serviceAccountToken volume renders in production only with security.allowInsecure=true, listed in NOTES"
else
  fail "projected serviceAccountToken with allowInsecure" "$(pod_violations "$out" 2>&1 || true)"
fi

if render "$out" values.prod.yaml --set components.web.podSecurityContext.seLinuxOptions.type=container_t \
  --set components.worker.securityContext.seLinuxOptions.type=container_init_t --set components.worker.securityContext.seLinuxOptions.level=s0 \
  && [ "$(yq -N "select(.kind == \"Deployment\" and .metadata.name == \"$FULLNAME-worker\") | .spec.template.spec.containers[0].securityContext.seLinuxOptions.type" "$out")" = "container_init_t" ]; then
  pass "SELinux types on the Pod Security baseline allowlist (and a level) render in production"
else
  fail "allowlisted SELinux types"
fi

if render "$out" values.prod.yaml --set-json 'components.worker.networkPolicy.extraEgress=[{"to":[{"ipBlock":{"cidr":"192.0.2.30/32"}}],"ports":[{"port":443,"protocol":"TCP"}]}]' \
  && [ "$(yq -N "select(.kind == \"NetworkPolicy\" and .metadata.name == \"$FULLNAME-worker\") | .spec.egress[] | select(.to[0].ipBlock.cidr == \"192.0.2.30/32\") | .ports[0].port" "$out")" = "443" ]; then
  pass "a scoped extraEgress rule renders in production"
else
  fail "scoped extraEgress"
fi

if render "$out" values.yaml --set components.worker.persistence.enabled=true --set components.worker.persistence.mountPath=/data --set persistence.storageClass=example-rwo \
  --set components.worker.persistence.size=1073741824 \
  && [ "$(yq -N 'select(.kind == "PersistentVolumeClaim") | .spec.resources.requests.storage' "$out")" = "1073741824" ]; then
  pass "an integer persistence.size passes the schema and renders as a quantity"
else
  fail "integer persistence.size"
fi

if render "$out" values.yaml --set components.web.replicas=3 --set-string components.web.pdb.maxUnavailable= \
  && [ "$(yq -N "select(.kind == \"PodDisruptionBudget\" and .metadata.name == \"$FULLNAME-web\") | .spec.minAvailable" "$out")" = "1" ]; then
  pass "pdb.maxUnavailable \"\" passes the schema and falls back to minAvailable"
else
  fail "pdb.maxUnavailable reset"
fi

if render "$out" values.yaml --set components.api.serviceAccount.name=example-api \
  --set components.api.persistence.enabled=true --set components.api.persistence.mountPath=/data --set persistence.storageClass=example-rwo \
  && [ "$(yq -N "select(.kind == \"Job\") | .spec.template.spec.serviceAccountName // \"none\"" "$out")" = "none" ] \
  && [ "$(yq -N "select(.kind == \"Job\") | .spec.template.spec.volumes[].name" "$out" | tr '\n' ' ')" = "tmp " ] \
  && [ "$(yq -N "select(.kind == \"Job\") | .spec.template.spec.containers[0] | (.ports // []) | length" "$out")" = "0" ]; then
  pass "a job inherits no ServiceAccount, persistence or ports from its component"
else
  fail "job forced keys"
fi

if render "$out" values.preprod.yaml --skip-schema-validation \
  --set-string ingress.enabled=false --set-string publicRoute.enabled=false --set-string access.rbac.enabled=false \
  && [ -z "$(yq -N 'select(.kind == "Ingress" or .kind == "HTTPRoute") | .metadata.name' "$out")" ] \
  && [ -z "$(yq -N "select(.kind == \"Role\" and (.metadata.name == \"$FULLNAME-operator\" or .metadata.name == \"$FULLNAME-viewer\")) | .metadata.name" "$out")" ] \
  && [ -n "$(yq -N 'select(.kind == "Role" and (.metadata.name | test("metrics-proxy$"))) | .metadata.name' "$out")" ]; then
  pass "enabled: \"false\" (a string) renders no Ingress, HTTPRoute or access RBAC"
else
  fail "string enabled flags"
fi

if render "$out" values.yaml --set externalSecrets.secrets.app-runtime.existingSecret=example-runtime \
  && [ -z "$(yq -N 'select(.kind == "ExternalSecret") | .metadata.name' "$out")" ] \
  && [ "$(yq -N 'select(.kind == "Deployment" and .metadata.name == "*-api") | .spec.template.spec.containers[0].envFrom[] | select(.secretRef) | .secretRef.name' "$out")" = "example-runtime" ]; then
  pass "existingSecret replaces the ExternalSecret"
else
  fail "existingSecret fallback"
fi

if render "$out" values.yaml \
  && [ "$(yq -N 'select(.kind == "ExternalSecret") | .metadata.name' "$out")" = "$FULLNAME-app-runtime" ] \
  && [ "$(yq -N "select(.kind == \"Deployment\" and .metadata.name == \"$FULLNAME-api\") | .spec.template.spec.containers[0].envFrom[] | select(.secretRef) | .secretRef.name" "$out")" = "$FULLNAME-app-runtime" ] \
  && helm template other "$APP" --namespace "$NAMESPACE" -f "$APP/values.yaml" >"$WORK/other.yaml" \
  && [ "$(yq -N 'select(.kind == "ExternalSecret") | .spec.target.name' "$WORK/other.yaml")" = "other-papita-app-example-app-runtime" ]; then
  pass "ExternalSecret and Secret names are release-prefixed and match envFrom (two releases never collide)"
else
  fail "release-prefixed secret names"
fi

if render "$out" values.yaml --set externalSecrets.secrets.app-runtime.targetName=example-shared \
  && [ "$(yq -N "select(.kind == \"Job\") | .spec.template.spec.containers[0].envFrom[] | select(.secretRef) | .secretRef.name" "$out")" = "example-shared" ] \
  && [ "$(yq -N 'select(.kind == "ExternalSecret") | .spec.target.name' "$out")" = "example-shared" ]; then
  pass "targetName overrides the release-prefixed Secret name consistently"
else
  fail "targetName override"
fi

if render "$out" values.yaml --set externalSecrets.asHook=true --set externalSecrets.secrets.app-runtime.asHook=null \
  && [ -z "$(pre_hook_violations "$out")" ]; then
  pass "global externalSecrets.asHook satisfies the pre hook Job"
else
  fail "global asHook" "$(pre_hook_violations "$out" 2>&1 || true)"
fi

if render "$out" values.yaml --set jobs.migrate.hook=post --set externalSecrets.secrets.app-runtime.asHook=false \
  && [ "$(yq -N "select(.kind == \"Job\") | .metadata.annotations[\"helm.sh/hook\"]" "$out")" = "post-install,post-upgrade" ] \
  && [ "$(yq -N "select(.kind == \"NetworkPolicy\" and .metadata.name == \"$FULLNAME-migrate\") | .metadata.annotations // {} | length" "$out")" = "0" ] \
  && [ -z "$(yq -N 'select(.kind == "ExternalSecret") | .metadata.annotations // {} | keys | .[]' "$out")" ]; then
  pass "a post hook Job may use a regular ExternalSecret and keeps a regular NetworkPolicy"
else
  fail "post hook Job"
fi

if render "$out" values.yaml --set-json 'externalSecrets.secrets.app-runtime.remoteKey="/a\ninjected: true"' \
  --set-json 'externalSecrets.store.name="store\nkind: Injected"' --set-json 'externalSecrets.refreshInterval="1h\ninjected: true"' \
  && [ "$(yq -N 'select(.kind == "ExternalSecret") | .spec.dataFrom[0].extract | keys | join(",")' "$out")" = "key" ] \
  && [ "$(yq -N 'select(.kind == "ExternalSecret") | .spec.secretStoreRef | keys | join(",")' "$out")" = "name,kind" ] \
  && [ "$(yq -N 'select(.kind == "ExternalSecret") | .spec | has("injected")' "$out")" = "false" ] \
  && [ "$(yq -N 'select(.kind == "ExternalSecret") | .spec.dataFrom[0].extract.key' "$out")" = "$(printf '/a\ninjected: true')" ]; then
  pass "ExternalSecret fields are quoted (a newline stays inside the value)"
else
  fail "ExternalSecret quoting"
fi

if render "$out" values.preprod.yaml --set access.rbac.allowExec=true --set access.rbac.allowJobCreate=true --set renderCheckNotes=true \
  && [ "$(yq -N "select(.kind == \"Role\" and .metadata.name == \"$FULLNAME-operator\") | .rules[] | select(.resources | any_c(. == \"pods/exec\")) | .verbs | join(\",\")" "$out")" = "create" ] \
  && [ "$(yq -N "select(.kind == \"Role\" and .metadata.name == \"$FULLNAME-operator\") | .rules[] | select((.resources | length) == 1 and .resources[0] == \"jobs\") | .verbs | join(\",\")" "$out")" = "create" ] \
  && notes_of "$out" | grep -q 'access.rbac.allowExec=true' \
  && notes_of "$out" | grep -q 'access.rbac.allowJobCreate=true'; then
  pass "operator exec and Job create render only behind their flags, announced in NOTES"
else
  fail "operator opt-in grants"
fi

if render "$out" values.yaml --set 'components.web.podLabels.example\.com/team=web' \
  && [ "$(yq -N "select(.kind == \"Deployment\" and .metadata.name == \"$FULLNAME-web\") | .spec.template.metadata.labels[\"example.com/team\"] + \"/\" + .spec.template.metadata.labels[\"app.kubernetes.io/component\"]" "$out")" = "web/web" ]; then
  pass "custom podLabels render next to the selector labels"
else
  fail "custom podLabels"
fi

if render "$out" values.yaml --set components.web.replicas=3 --set components.web.pdb.minAvailable=2 \
  && [ "$(yq -N "select(.kind == \"PodDisruptionBudget\" and .metadata.name == \"$FULLNAME-web\") | .spec.minAvailable" "$out")" = "2" ]; then
  pass "PDB with minAvailable below replicas renders"
else
  fail "PDB minAvailable < replicas"
fi

if render "$out" values.yaml --set components.web.replicas=3 --set-string 'components.web.pdb.minAvailable=60%' \
  && [ "$(yq -N "select(.kind == \"PodDisruptionBudget\" and .metadata.name == \"$FULLNAME-web\") | .spec.minAvailable" "$out")" = "60%" ]; then
  pass "PDB with a percentage minAvailable that rounds up below replicas renders"
else
  fail "PDB percentage minAvailable"
fi

if render "$out" values.yaml --set jobs.migrate.hook=post --set jobs.migrate.hookWeight=-20 --set externalSecrets.secrets.app-runtime.asHook=false \
  && [ "$(yq -N 'select(.kind == "Job") | .metadata.annotations["helm.sh/hook-weight"]' "$out")" = "-20" ]; then
  pass "a post hook Job may use a weight below -9 (schema floor applies to pre hooks only)"
else
  fail "post hook weight below -9"
fi

if render "$out" values.yaml --skip-schema-validation \
  --set-json 'components.nightly.suspend="false\nhostNetwork: true"' \
  --set-json 'components.web.automountServiceAccountToken="false\nhostNetwork: true"' \
  && ! grep -q 'hostNetwork' "$out" \
  && [ "$(yq -N "select(.kind == \"CronJob\") | .spec.suspend" "$out")" = "false" ] \
  && [ "$(yq -N "select(.kind == \"Deployment\" and .metadata.name == \"$FULLNAME-web\") | .spec.template.spec.automountServiceAccountToken" "$out")" = "false" ]; then
  pass "injection: boolean fields render as true/false only (suspend, automountServiceAccountToken)"
else
  fail "boolean field injection" "$(grep -n 'hostNetwork' "$out" 2>&1 || true)"
fi

if render "$out" values.preprod.yaml \
  && [ "$(yq -N "select(.kind == \"Role\" and .metadata.name == \"$FULLNAME-operator\") | .rules[] | select(.resources[0] == \"deployments/scale\") | .verbs | join(\",\")" "$out")" = "get,patch,update" ] \
  && render "$out" values.preprod.yaml --set access.rbac.allowDeploymentPatch=true --set renderCheckNotes=true \
  && [ "$(yq -N "select(.kind == \"Role\" and .metadata.name == \"$FULLNAME-operator\") | .rules[] | select(.resources[0] == \"deployments\" and .resourceNames != null) | .verbs | join(\",\")" "$out")" = "patch,update" ] \
  && notes_of "$out" | grep -q 'access.rbac.allowDeploymentPatch=true'; then
  pass "operators can scale by default; Deployment patch/update only behind allowDeploymentPatch, announced in NOTES"
else
  fail "operator Deployment patch flag"
fi

if render "$out" values.prod.yaml --skip-schema-validation --set access.rbac.enabled=true --set-string access.rbac.allowExec=yes \
  && [ -z "$(yq -N 'select(.kind == "Role") | .rules[] | select(.resources | any_c(. == "pods/exec")) | .verbs[]' "$out")" ]; then
  pass "an RBAC grant flag that is not literally true grants nothing"
else
  fail "non-boolean RBAC flag"
fi

ORIGIN_VALUE="$(od -An -tx1 -N24 /dev/urandom | tr -d ' \n')"
if render "$out" values.prod.yaml --set "publicRoute.originVerify.value=$ORIGIN_VALUE" \
  && [ "$(yq -N 'select(.kind == "HTTPRoute") | .spec.parentRefs[0].namespace + "/" + .spec.parentRefs[0].name' "$out")" = "envoy-gateway-system/public" ] \
  && [ "$(yq -N 'select(.kind == "HTTPRoute") | .spec.rules[].matches[] | select((.headers // []) | length == 0) | .path.value' "$out")" = "" ] \
  && [ "$(yq -N 'select(.kind == "HTTPRoute") | .spec.rules | length' "$out")" -ge 1 ]; then
  pass "HTTPRoute attaches to public/envoy-gateway-system and every rule matches origin-verify"
else
  fail "HTTPRoute origin-verify"
fi

if render "$out" values.prod.yaml --set renderCheckNotes=true \
  && [ -z "$(yq -N 'select(.kind == "HTTPRoute") | .metadata.name' "$out")" ] \
  && notes_of "$out" | grep -q 'could not be read, so the HTTPRoute was NOT rendered'; then
  pass "prod overlay withholds the HTTPRoute until its origin-verify Secret resolves, warned in NOTES"
else
  fail "prod overlay HTTPRoute fail-closed"
fi

if render "$out" values.prod.yaml --set publicRoute.originVerify.required=false --set publicRoute.originVerify.existingSecret= \
  --set security.allowInsecure=true --set renderCheckNotes=true \
  && [ "$(yq -N 'select(.kind == "HTTPRoute") | .spec.rules | length' "$out")" -ge 1 ] \
  && [ -z "$(yq -N 'select(.kind == "HTTPRoute") | .spec.rules[].matches[] | select(.headers) | .path.value' "$out")" ] \
  && notes_of "$out" | grep -q 'allowed by security.allowInsecure=true' \
  && notes_of "$out" | grep -q -- '- publicRoute.originVerify.required=false'; then
  pass "production route without origin verify renders only with security.allowInsecure=true, listed in NOTES"
else
  fail "production originVerify.required=false with allowInsecure"
fi

if render "$out" values.yaml --set publicRoute.enabled=true --set 'publicRoute.hostnames={app.example.com}' \
  --set publicRoute.originVerify.required=false --set renderCheckNotes=true \
  && [ "$(yq -N 'select(.kind == "HTTPRoute") | .spec.rules | length' "$out")" -ge 1 ] \
  && notes_of "$out" | grep -q -- '- publicRoute.originVerify.required=false'; then
  pass "originVerify.required=false outside production is an announced opt-out"
else
  fail "originVerify.required=false opt-out in NOTES"
fi

if render "$out" values.prod.yaml --set publicRoute.originVerify.required=true --set publicRoute.originVerify.existingSecret=example-origin-verify \
  && [ -z "$(yq -N 'select(.kind == "HTTPRoute") | .metadata.name' "$out")" ]; then
  pass "HTTPRoute is withheld (fail closed) when the origin-verify Secret cannot be read"
else
  fail "HTTPRoute fail-closed"
fi

LONG_RELEASE="release-name-that-is-deliberately-long-to-test-trunc"
if helm template "$LONG_RELEASE" "$APP" --namespace "$NAMESPACE" -f "$APP/values.yaml" -f "$APP/values.preprod.yaml" >"$out" \
  && [ -z "$(yq -N 'select(.metadata.name | length > 63) | .metadata.name' "$out")" ] \
  && [ "$(yq -N 'select(.kind == "Deployment") | .metadata.name' "$out" | sort -u | wc -l | tr -d ' ')" = "3" ]; then
  pass "names stay <= 63 chars and unique with a long release name"
else
  fail "63-char names"
fi

printf '\n%d passed, %d failed\n' "$PASSED" "$FAILED"
[ "$FAILED" -eq 0 ]
