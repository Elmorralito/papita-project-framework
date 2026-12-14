#!/usr/bin/env bash
# Guarded deploy of Minimal App to the lab (dev) environment from a developer machine.
# Preprod and prod never deploy from here: they go through the release workflow and Argo CD.
#
#   deploy/scripts/papita-deploy.sh plan           render the chart, check it, show the diff
#   deploy/scripts/papita-deploy.sh secrets FILE   create or update the runtime Secret from a
#                                                  private, untracked KEY=value file
#   deploy/scripts/papita-deploy.sh apply          plan, confirm, helm upgrade --install, verify
#   deploy/scripts/papita-deploy.sh verify         rollout status and isolation probes
#
# The namespace, release and environment are constants on purpose: change them in this file,
# in review, never from the command line.
set -euo pipefail
umask 077

readonly ENVIRONMENT="dev"
readonly NAMESPACE="minimal-app-dev"
readonly RELEASE="minimal-app"
readonly RUNTIME_SECRET="minimal-app-dev-runtime"
readonly API_SERVICE="minimal-app-api"
readonly PROBE_IMAGE="docker.io/library/busybox:1.37@sha256:a7dbc319b1438115a207e11930dc4bb3e643dcb3ec0bdd694bb36cd8fad289ec"
readonly PROD_PATTERN='(^|[^a-z0-9])(prod|production|live)([^a-z0-9]|$)'

REPO_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
readonly REPO_ROOT
readonly CHART_DIR="${REPO_ROOT}/deploy/chart"
readonly -a VALUES=(-f "${CHART_DIR}/values.yaml" -f "${CHART_DIR}/values.dev.yaml")

WORK_DIR=""
CONTEXT=""

die() { echo "papita-deploy: $*" >&2; exit 1; }
info() { echo "papita-deploy: $*" >&2; }
lower() { tr '[:upper:]' '[:lower:]' <<< "$1"; }

cleanup() {
  if [[ -n "${WORK_DIR}" && -d "${WORK_DIR}" ]]; then
    rm -rf -- "${WORK_DIR}"
  fi
}
trap cleanup EXIT

refuse_ci() {
  local var
  for var in CI GITHUB_ACTIONS GITLAB_CI BUILDKITE JENKINS_URL TF_BUILD; do
    if [[ -n "${!var:-}" ]]; then
      die "refusing to run in CI (${var} is set); environments deploy through GitOps"
    fi
  done
  [[ -t 0 ]] || die "needs an interactive terminal"
}

require_tools() {
  local tool
  for tool in kubectl helm; do
    command -v "${tool}" > /dev/null || die "${tool} is required"
  done
}

assert_not_prod() {
  CONTEXT=$(kubectl config current-context 2> /dev/null) || die "no current kube context"
  local name
  for name in "${CONTEXT}" "${NAMESPACE}" "${ENVIRONMENT}"; do
    if grep -Eq "${PROD_PATTERN}" <<< "$(lower "${name}")"; then
      die "'${name}' looks like production; refusing"
    fi
  done
  kubectl get namespace "${NAMESPACE}" > /dev/null 2>&1 \
    || die "namespace ${NAMESPACE} does not exist in context ${CONTEXT}; ask a cluster admin to create it"
  local label
  label=$(kubectl get namespace "${NAMESPACE}" -o jsonpath='{.metadata.labels.papita\.io/environment}')
  if [[ -n "${label}" && "${label}" != "${ENVIRONMENT}" ]]; then
    die "namespace ${NAMESPACE} is labelled papita.io/environment=${label}, not ${ENVIRONMENT}"
  fi
}

preflight() {
  local missing=0 resource
  for resource in \
    deployments.apps services configmaps secrets serviceaccounts jobs.batch \
    networkpolicies.networking.k8s.io ingresses.networking.k8s.io poddisruptionbudgets.policy pods; do
    if ! kubectl auth can-i create "${resource}" -n "${NAMESPACE}" --quiet; then
      info "missing permission in ${NAMESPACE}: create ${resource}"
      missing=1
    fi
  done
  (( missing == 0 )) || die "the current identity cannot deploy to ${NAMESPACE}"
}

confirm() {
  local answer
  printf 'Context %s, namespace %s, release %s.\n%s\nType the namespace to continue: ' \
    "${CONTEXT}" "${NAMESPACE}" "${RELEASE}" "$1" >&2
  read -r answer
  [[ "${answer}" == "${NAMESPACE}" ]] || die "not confirmed"
}

guard() {
  refuse_ci
  require_tools
  assert_not_prod
  preflight
}

render() {
  WORK_DIR=$(mktemp -d)
  if [[ ! -d "${CHART_DIR}/charts" ]]; then
    helm dependency build "${CHART_DIR}" > /dev/null
  fi
  helm template "${RELEASE}" "${CHART_DIR}" -n "${NAMESPACE}" "${VALUES[@]}" > "${WORK_DIR}/rendered.yaml"
  if grep -Eq '^kind: Secret$' "${WORK_DIR}/rendered.yaml"; then
    die "the render contains a Secret object; secrets come from ExternalSecrets or 'secrets'"
  fi
  if grep -Eq '@sha256:0{64}' "${WORK_DIR}/rendered.yaml"; then
    die "an image still has the all-zero digest; pin the lab images in deploy/chart/values.dev.yaml"
  fi
  info "rendered objects:"
  grep -E '^kind: ' "${WORK_DIR}/rendered.yaml" | sort | uniq -c >&2
}

cmd_plan() {
  guard
  render
  if helm plugin list 2> /dev/null | grep -q '^diff'; then
    helm diff upgrade "${RELEASE}" "${CHART_DIR}" -n "${NAMESPACE}" "${VALUES[@]}" --allow-unreleased
  else
    info "install the helm-diff plugin to see the change against the running release"
  fi
}

cmd_secrets() {
  local file="${1:-}"
  [[ -n "${file}" ]] || die "usage: $0 secrets FILE"
  [[ -f "${file}" && ! -L "${file}" ]] || die "${file} is not a regular file"
  local mode
  mode=$(stat -f '%Lp' "${file}" 2> /dev/null || stat -c '%a' "${file}")
  [[ "${mode}" =~ ^[0-7]00$ ]] || die "${file} is readable by others; run: chmod 600 ${file}"
  if git -C "${REPO_ROOT}" ls-files --error-unmatch -- "${file}" > /dev/null 2>&1; then
    die "${file} is tracked by git; secrets files must stay out of the repository"
  fi
  local keys
  keys=$(grep -Ev '^[[:space:]]*(#|$)' "${file}" | cut -d= -f1)
  [[ -n "${keys}" ]] || die "${file} has no KEY=value lines"
  if grep -Evq '^[A-Z][A-Z0-9_]*$' <<< "${keys}"; then
    die "${file} has lines that are not KEY=value with an uppercase KEY"
  fi
  guard
  info "keys (values are never printed):"
  local key
  while IFS= read -r key; do
    printf '  %s\n' "${key}" >&2
  done <<< "${keys}"
  confirm "Create or update Secret ${RUNTIME_SECRET} from ${file}."
  kubectl create secret generic "${RUNTIME_SECRET}" -n "${NAMESPACE}" --from-env-file="${file}" \
    --dry-run=client -o yaml | kubectl apply -f - > /dev/null
  kubectl label secret "${RUNTIME_SECRET}" -n "${NAMESPACE}" --overwrite \
    app.kubernetes.io/managed-by=papita-deploy app.kubernetes.io/part-of="${RELEASE}" > /dev/null
  info "Secret ${RUNTIME_SECRET} updated"
}

cmd_apply() {
  guard
  if grep -q "existingSecret: ${RUNTIME_SECRET}" "${CHART_DIR}/values.dev.yaml" \
    && ! kubectl get secret "${RUNTIME_SECRET}" -n "${NAMESPACE}" > /dev/null 2>&1; then
    die "Secret ${RUNTIME_SECRET} is missing; run: $0 secrets FILE"
  fi
  render
  confirm "Run helm upgrade --install --atomic --wait with deploy/chart/values.dev.yaml."
  helm upgrade --install "${RELEASE}" "${CHART_DIR}" -n "${NAMESPACE}" "${VALUES[@]}" \
    --atomic --wait --timeout 10m
  verify
}

# A pod with no app labels must not reach the API: the chart's NetworkPolicies only admit
# declared peers. Some CNIs (plain flannel, for one) do not enforce policies at all.
isolation_probe() {
  local target="http://${API_SERVICE}:$1$2" name overrides result
  name="papita-probe-$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')"
  overrides=$(cat << JSON
{"spec":{"automountServiceAccountToken":false,"securityContext":{"runAsNonRoot":true,"runAsUser":65534,"seccompProfile":{"type":"RuntimeDefault"}},"containers":[{"name":"probe","image":"${PROBE_IMAGE}","command":["sh","-c","if wget -q -T 3 -O /dev/null ${target}; then echo reached; else echo blocked; fi"],"securityContext":{"allowPrivilegeEscalation":false,"readOnlyRootFilesystem":true,"capabilities":{"drop":["ALL"]}},"resources":{"limits":{"cpu":"50m","memory":"16Mi"}}}]}}
JSON
)
  result=$(kubectl run "${name}" -n "${NAMESPACE}" --image="${PROBE_IMAGE}" --restart=Never --rm -i \
    --quiet --overrides="${overrides}" --pod-running-timeout=60s 2> /dev/null || true)
  case "${result}" in
    *blocked*) info "isolation: an unlabelled pod cannot reach ${target} (expected)" ;;
    *reached*)
      info "WARNING: an unlabelled pod reached ${target}; NetworkPolicies are not enforced"
      return 1
      ;;
    *)
      info "the isolation probe pod did not run (pod security or quota?); isolation is unverified"
      return 1
      ;;
  esac
}

verify() {
  local deployment failed=0
  for deployment in $(kubectl get deployments -n "${NAMESPACE}" \
    -l "app.kubernetes.io/instance=${RELEASE}" -o name); do
    kubectl rollout status "${deployment}" -n "${NAMESPACE}" --timeout=5m
  done
  isolation_probe 8000 /health/live || failed=1
  isolation_probe 9100 /metrics || failed=1
  (( failed == 0 )) || die "verification found isolation problems"
}

cmd_verify() {
  guard
  verify
}

case "${1:-}" in
  plan) cmd_plan ;;
  secrets) shift; cmd_secrets "$@" ;;
  apply) cmd_apply ;;
  verify) cmd_verify ;;
  *) echo "usage: $0 plan|secrets FILE|apply|verify" >&2; exit 2 ;;
esac
