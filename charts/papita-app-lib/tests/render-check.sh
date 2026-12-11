#!/usr/bin/env bash
# Offline render checks for papita-app-lib, driven through the example application chart.
#
# Templates every overlay (dev, preprod, prod) and asserts that every pod is hardened, every
# workload has its own NetworkPolicy next to the release default-deny, and no image is :latest.
# Then asserts that rendering FAILS for unsafe values (latest tag, missing resources, persistence
# without a StorageClass, global or unannounced production opt-outs, ...).
#
# Needs helm (v3.8+) and mikefarah yq v4. Never talks to a cluster or the network: the charts are
# copied to a temp dir and the file:// dependency is vendored with --skip-refresh.
#
# Usage: charts/papita-app-lib/tests/render-check.sh   (EXAMPLE_CHART=<dir> to test another app chart)
set -euo pipefail

LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EXAMPLE_SRC="${EXAMPLE_CHART:-$(dirname "$LIB_DIR")/papita-app-example}"
RELEASE="example"
NAMESPACE="example"
WORKLOAD_KINDS='.kind == "Deployment" or .kind == "StatefulSet" or .kind == "DaemonSet" or .kind == "Job" or .kind == "CronJob"'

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

helm dependency update --skip-refresh "$APP" >/dev/null

# render <out-file> <overlay-file> [helm args...]
render() {
  local out="$1" overlay="$2"
  shift 2
  helm template "$RELEASE" "$APP" --namespace "$NAMESPACE" \
    -f "$APP/values.yaml" -f "$APP/$overlay" "$@" >"$out"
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
    (if $pod.automountServiceAccountToken != false then $id + ": automountServiceAccountToken is not false" else null end),
    (if $pod.enableServiceLinks != false then $id + ": enableServiceLinks is not false" else null end),
    (if $pod.terminationGracePeriodSeconds == null then $id + ": terminationGracePeriodSeconds is missing" else null end),
    (if ([($pod.volumes // [])[] | select(.name == "tmp" and .emptyDir.sizeLimit != null)] | length) == 0 then $id + ": no /tmp emptyDir volume with sizeLimit" else null end),
    (((($pod.containers // []) + ($pod.initContainers // []))[]) as $ctr
      | ($id + "[" + $ctr.name + "]") as $cid
      | [
          (if $ctr.securityContext.readOnlyRootFilesystem != true then $cid + ": readOnlyRootFilesystem is not true" else null end),
          (if $ctr.securityContext.allowPrivilegeEscalation != false then $cid + ": allowPrivilegeEscalation is not false" else null end),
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

check_overlay() {
  local env="$1" overlay="$2" out="$WORK/render-$1.yaml" violations missing count
  printf '%s overlay (%s)\n' "$env" "$overlay"
  if ! helm lint "$APP" -f "$APP/values.yaml" -f "$APP/$overlay" >"$WORK/lint-$env.txt" 2>&1; then
    fail "$env: helm lint" "$(cat "$WORK/lint-$env.txt")"
    return
  fi
  pass "$env: helm lint"
  if ! render "$out" "$overlay" 2>"$WORK/render-$env.err"; then
    fail "$env: helm template" "$(cat "$WORK/render-$env.err")"
    return
  fi
  pass "$env: helm template"

  count="$(yq -N "select($WORKLOAD_KINDS) | .kind" "$out" | wc -l | tr -d ' ')"
  if [ "$count" -ge 5 ]; then pass "$env: $count workloads rendered"; else fail "$env: expected >= 5 workloads, got $count"; fi

  violations="$(pod_violations "$out")"
  if [ -z "$violations" ]; then pass "$env: every pod spec is hardened"; else fail "$env: pod hardening" "$violations"; fi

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

  if [ -z "$(yq -N 'select(.metadata.labels != null and .metadata.labels["papita.io/client"] != "tenant-a") | .kind + "/" + .metadata.name' "$out")" ]; then
    pass "$env: every object carries papita.io/client"
  else
    fail "$env: objects without the client label"
  fi

  if [ -z "$(yq -N 'select(.kind == "ServiceAccount" and .automountServiceAccountToken != false) | .metadata.name' "$out")" ]; then
    pass "$env: ServiceAccounts do not automount tokens"
  else
    fail "$env: ServiceAccount automounts its token"
  fi

  if [ -z "$(yq -N 'select(.kind == "Ingress") | .spec.rules[].http.paths[] | select(.path | test("^/metrics")) | .path' "$out")" ]; then
    pass "$env: /metrics is not routed by ingress"
  else
    fail "$env: /metrics exposed through ingress"
  fi

  if [ "$(yq -N 'select(.kind == "Job") | select(.spec.ttlSecondsAfterFinished != null) | select(.metadata.annotations["helm.sh/hook"] != null or .metadata.annotations["argocd.argoproj.io/hook"] == "PreSync") | .metadata.name' "$out" | wc -l | tr -d ' ')" -ge 1 ]; then
    pass "$env: migration Job is a pre-sync hook with ttlSecondsAfterFinished"
  else
    fail "$env: migration Job hook/ttl missing"
  fi
}

# expect_fail <description> <stderr regex> <overlay> [helm args...]
expect_fail() {
  local desc="$1" pattern="$2" overlay="$3" err="$WORK/expect-fail.err"
  shift 3
  if render "$WORK/expect-fail.yaml" "$overlay" "$@" 2>"$err"; then
    fail "fails: $desc" "render succeeded"
  elif grep -Eq "$pattern" "$err"; then
    pass "fails: $desc"
  else
    fail "fails: $desc" "unexpected error: $(cat "$err")"
  fi
}

check_overlay dev values.yaml
check_overlay preprod values.preprod.yaml
check_overlay prod values.prod.yaml

printf 'negative renders\n'
expect_fail "component image tag latest" 'components\.api\.image\.tag is "latest"' values.yaml --set components.api.image.tag=latest
expect_fail "global image tag latest" 'image\.tag is "latest"' values.yaml --set image.tag=latest
expect_fail "image without digest or tag" 'components\.web\.image has no digest or tag' values.yaml --set components.web.image.digest=null
expect_fail "missing resources" 'components\.api\.resources must set' values.yaml --set components.api.resources=null
expect_fail "missing memory limit" 'components\.worker\.resources must set' values.yaml --set components.worker.resources.limits=null
expect_fail "persistence without storageClass" 'persistence\.storageClass' values.yaml --set components.worker.persistence.enabled=true --set components.worker.persistence.mountPath=/data
expect_fail "global readOnlyRootFilesystem opt-out" 'global security opt-out' values.yaml --set security.containerSecurityContext.readOnlyRootFilesystem=false
expect_fail "global runAsNonRoot opt-out" 'global security opt-out' values.yaml --set security.podSecurityContext.runAsNonRoot=false
expect_fail "global token automount" 'global security opt-out' values.yaml --set security.automountServiceAccountToken=true
expect_fail "disabling /tmp emptyDir" 'tmpEmptyDir cannot be disabled' values.yaml --set security.tmpEmptyDir=false
expect_fail "production opt-out without allowInsecure" 'production render with security opt-outs' values.prod.yaml --set components.web.securityContext.readOnlyRootFilesystem=false
expect_fail "production NetworkPolicy disabled" 'networkPolicy\.enabled=false' values.prod.yaml --set networkPolicy.enabled=false
expect_fail "ExternalSecret without store name" 'externalSecrets\.store\.name is required' values.yaml --set externalSecrets.store.name=
expect_fail "public route without origin verify" 'originVerify' values.yaml --set publicRoute.enabled=true --set 'publicRoute.hostnames={app.example.com}'
expect_fail "/metrics on ingress" '/metrics is only reachable' values.yaml --set 'ingress.paths[0].path=/metrics'
expect_fail "unknown egress token" 'unknown entry "internet"' values.yaml --set 'components.worker.networkPolicy.egress={dns,internet}'
expect_fail "cronjob without schedule" 'schedule is required' values.yaml --set components.nightly.schedule=

printf 'positive renders\n'
out="$WORK/positive.yaml"

if render "$out" values.yaml --set components.worker.persistence.enabled=true --set components.worker.persistence.mountPath=/data --set persistence.storageClass=example-rwo \
  && [ "$(yq -N 'select(.kind == "PersistentVolumeClaim") | .spec.storageClassName' "$out")" = "example-rwo" ]; then
  pass "persistence renders a PVC with the configured storageClass"
else
  fail "persistence with storageClass"
fi

if render "$out" values.yaml --set components.web.securityContext.readOnlyRootFilesystem=false --set renderCheckNotes=true \
  && [ "$(pod_violations "$out")" = "Deployment/$RELEASE-papita-app-example-web[web]: readOnlyRootFilesystem is not true" ] \
  && yq -N 'select(.metadata.name == "render-check-notes") | .data.notes' "$out" | grep -q 'components.web.securityContext.readOnlyRootFilesystem=false'; then
  pass "per-component opt-out affects only that component and is announced in NOTES"
else
  fail "per-component opt-out" "$(pod_violations "$out" 2>&1 || true)"
fi

if render "$out" values.prod.yaml --set components.web.securityContext.readOnlyRootFilesystem=false --set security.allowInsecure=true --set renderCheckNotes=true \
  && yq -N 'select(.metadata.name == "render-check-notes") | .data.notes' "$out" | grep -q 'allowed by security.allowInsecure=true'; then
  pass "production opt-out renders only with security.allowInsecure=true, announced in NOTES"
else
  fail "production allowInsecure opt-out"
fi

if render "$out" values.yaml --set externalSecrets.secrets.app-runtime.existingSecret=example-runtime \
  && [ -z "$(yq -N 'select(.kind == "ExternalSecret") | .metadata.name' "$out")" ] \
  && [ "$(yq -N 'select(.kind == "Deployment" and .metadata.name == "*-api") | .spec.template.spec.containers[0].envFrom[] | select(.secretRef) | .secretRef.name' "$out")" = "example-runtime" ]; then
  pass "existingSecret replaces the ExternalSecret"
else
  fail "existingSecret fallback"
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

if render "$out" values.prod.yaml && [ -z "$(yq -N 'select(.kind == "HTTPRoute") | .metadata.name' "$out")" ]; then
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
