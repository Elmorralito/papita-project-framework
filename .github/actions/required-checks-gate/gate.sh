#!/usr/bin/env bash
# Assert that a commit's checks passed, using the GraphQL statusCheckRollup.
#
#   merged-pr  find the pull request whose merge commit is exactly SHA and evaluate its head commit
#   commit     evaluate SHA itself
#
# Pass: at least one context remains after IGNORE_CHECKS; every CheckRun is COMPLETED with SUCCESS,
# NEUTRAL or SKIPPED; every StatusContext is SUCCESS; every REQUIRED_CHECKS name is present, all its
# contexts pass and at least one of them is SUCCESS (a skipped required check does not count).
#
# Env: SHA, MODE, REQUIRED_CHECKS and IGNORE_CHECKS (newline lists), GITHUB_REPOSITORY, GH_TOKEN,
#      GITHUB_STEP_SUMMARY and GITHUB_OUTPUT (optional).
# Exit: 0 pass, 1 gate failed, 2 invalid input.
#
# Usage: gate.sh | gate.sh --self-test
# shellcheck disable=SC2016 # GraphQL variables, jq programs and Markdown backticks are literal.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MAX_PAGES=50

PRS_QUERY='query($owner: String!, $name: String!, $oid: GitObjectID!, $after: String) {
  repository(owner: $owner, name: $name) {
    object(oid: $oid) {
      ... on Commit {
        associatedPullRequests(first: 100, after: $after) {
          pageInfo { hasNextPage endCursor }
          nodes { number state headRefOid mergeCommit { oid } }
        }
      }
    }
  }
}'

ROLLUP_QUERY='query($owner: String!, $name: String!, $oid: GitObjectID!, $after: String) {
  repository(owner: $owner, name: $name) {
    object(oid: $oid) {
      ... on Commit {
        statusCheckRollup {
          contexts(first: 100, after: $after) {
            pageInfo { hasNextPage endCursor }
            nodes {
              __typename
              ... on CheckRun { name status conclusion }
              ... on StatusContext { context state }
            }
          }
        }
      }
    }
  }
}'

# Normalises contexts, drops ignored ones and lists every reason the gate fails.
EVALUATE='
  def clean: gsub("[\u0000-\u001f\u007f]"; " ");
  [ .[] | if .__typename == "CheckRun" then
      { name: (.name | clean), kind: "check",
        state: (if .status == "COMPLETED" then (.conclusion // "NONE") else .status end) }
    else
      { name: (.context | clean), kind: "status", state: .state }
    end
    | .ok = (.state == "SUCCESS" or (.kind == "check" and (.state == "NEUTRAL" or .state == "SKIPPED")))
    | .ignored = (.name as $n | $ignore | index([$n]) != null)
    | .required = (.name as $n | $required | index([$n]) != null) ] as $all
  | [ $all[] | select(.ignored | not) ] as $ctx
  | {
      rows: ($all + [ $required[] as $r | select([ $ctx[] | select(.name == $r) ] | length == 0)
                      | { name: $r, kind: "required", state: "MISSING", ok: false, ignored: false, required: true } ]),
      problems: (
        (if ($ctx | length) == 0 then ["no checks or statuses were reported (after ignore-checks)"] else [] end)
        + [ $ctx[] | select(.ok | not) | "\(.kind) \"\(.name)\" is \(.state)" ]
        + [ $required[] as $r | [ $ctx[] | select(.name == $r) ] as $m
            | if ($m | length) == 0 then "required check \"\($r)\" did not run"
              elif ([ $m[] | select(.state == "SUCCESS") ] | length) == 0 then "required check \"\($r)\" did not succeed"
              else empty end ]
      )
    }'

die() {
  printf '::error::required-checks-gate: %s\n' "$1" >&2
  exit "${2:-1}"
}

# names_json <newline list>: trimmed, non-empty, unique names as a JSON array.
names_json() {
  jq -cn --arg s "$1" '$s | split("\n") | map(sub("^\\s+"; "") | sub("\\s+$"; "")) | map(select(length > 0)) | unique'
}

# graphql <prs|rollup> <oid> [cursor]
graphql() {
  local kind="$1" oid="$2" after="${3:-}" query
  if [ -n "${GATE_FIXTURE:-}" ]; then
    jq -ce --arg k "$kind-${after:-first}" '.[$k]' "$GATE_FIXTURE"
    return
  fi
  case "$kind" in
    prs) query="$PRS_QUERY" ;;
    rollup) query="$ROLLUP_QUERY" ;;
  esac
  local -a args=(api graphql -f "query=$query" -f "owner=$OWNER" -f "name=$NAME" -f "oid=$oid")
  if [ -n "$after" ]; then args+=(-f "after=$after"); fi
  gh "${args[@]}"
}

# collect <prs|rollup> <oid> <connection path>: every node across all pages as one JSON array.
collect() {
  local kind="$1" oid="$2" path="$3" after="" page conn all='[]' pages=0
  while :; do
    pages=$((pages + 1))
    [ "$pages" -le "$MAX_PAGES" ] || die "more than $MAX_PAGES pages of $kind for $oid"
    page="$(graphql "$kind" "$oid" "$after")" || die "GraphQL request for $kind failed"
    if jq -e '(.errors // []) | length > 0' >/dev/null <<<"$page"; then
      die "GraphQL error: $(jq -r '[.errors[].message] | join("; ")' <<<"$page")"
    fi
    jq -e '.data.repository.object' >/dev/null <<<"$page" || die "commit $oid was not found in $REPO"
    conn="$(jq -c ".data.repository.object$path // {nodes: [], pageInfo: {hasNextPage: false}}" <<<"$page")"
    all="$(jq -c --argjson acc "$all" '$acc + (.nodes // [])' <<<"$conn")"
    [ "$(jq -r '.pageInfo.hasNextPage' <<<"$conn")" = true ] || break
    after="$(jq -r '.pageInfo.endCursor // empty' <<<"$conn")"
    [ -n "$after" ] || die "pagination for $kind returned no cursor"
  done
  printf '%s\n' "$all"
}

write_summary() {
  local result="$1" target="$2" pr="$3" verdict="$4"
  [ -n "${GITHUB_STEP_SUMMARY:-}" ] || return 0
  {
    printf '### Required checks gate: %s\n\n' "$verdict"
    printf 'Mode `%s`, evaluated commit `%s`' "$MODE" "$target"
    if [ -n "$pr" ]; then printf ' (head of pull request #%s merged as `%s`)' "$pr" "$SHA"; fi
    printf '\n\n| Check | Type | State | Required | Result |\n|---|---|---|---|---|\n'
    jq -r '.rows[] | [ (.name | gsub("\\|"; "\\|")), .kind, .state, (if .required then "yes" else "" end),
            (if .ignored then "ignored" elif .ok then "pass" else "FAIL" end) ]
          | "| " + join(" | ") + " |"' <<<"$result"
  } >>"$GITHUB_STEP_SUMMARY"
}

run_gate() {
  [[ "${SHA:-}" =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ ]] || die "sha must be a full commit SHA (40 or 64 lowercase hex characters)" 2
  case "${MODE:-}" in
    merged-pr | commit) ;;
    *) die "mode must be merged-pr or commit" 2 ;;
  esac
  REPO="${GITHUB_REPOSITORY:-}"
  [[ "$REPO" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || die "GITHUB_REPOSITORY must be owner/name" 2
  OWNER="${REPO%%/*}"
  NAME="${REPO#*/}"
  if [ -z "${GATE_FIXTURE:-}" ] && [ -z "${GH_TOKEN:-}" ]; then die "token is empty" 2; fi

  local required ignore target="$SHA" pr="" prs matches contexts result problems
  required="$(names_json "${REQUIRED_CHECKS:-}")"
  ignore="$(names_json "${IGNORE_CHECKS:-}")"

  if [ "$MODE" = merged-pr ]; then
    prs="$(collect prs "$SHA" .associatedPullRequests)" || exit 1
    matches="$(jq -c --arg sha "$SHA" '[ .[] | select(.state == "MERGED" and .mergeCommit.oid == $sha) ]' <<<"$prs")"
    case "$(jq length <<<"$matches")" in
      0) die "no merged pull request has merge commit $SHA" ;;
      1) ;;
      *) die "more than one pull request claims merge commit $SHA" ;;
    esac
    pr="$(jq -r '.[0].number' <<<"$matches")"
    target="$(jq -r '.[0].headRefOid' <<<"$matches")"
    [[ "$target" =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ ]] || die "pull request #$pr has no usable head commit"
  fi

  contexts="$(collect rollup "$target" .statusCheckRollup.contexts)" || exit 1
  result="$(jq -c --argjson required "$required" --argjson ignore "$ignore" "$EVALUATE" <<<"$contexts")"
  problems="$(jq -r '.problems[]' <<<"$result")"

  if [ -n "${GITHUB_OUTPUT:-}" ]; then
    printf 'evaluated-sha=%s\npr-number=%s\n' "$target" "$pr" >>"$GITHUB_OUTPUT"
  fi
  if [ -n "$problems" ]; then
    write_summary "$result" "$target" "$pr" "failed"
    while IFS= read -r line; do printf '::error::required-checks-gate: %s\n' "$line" >&2; done <<<"$problems"
    exit 1
  fi
  write_summary "$result" "$target" "$pr" "passed"
  printf 'required-checks-gate: %s checks passed on %s\n' "$(jq '[.rows[] | select(.ignored | not)] | length' <<<"$result")" "$target"
}

# Cases: name|mode|sha|required (;-separated)|ignore (;-separated)|expected exit code
SELF_TEST_CASES='pass-commit|commit|1111111111111111111111111111111111111111|CI gate||0
failing-check|commit|1111111111111111111111111111111111111111|CI gate||1
missing-required|commit|1111111111111111111111111111111111111111|CI gate;security||1
required-skipped|commit|1111111111111111111111111111111111111111|CI gate||1
pending-check|commit|1111111111111111111111111111111111111111|||1
ignored-running|commit|1111111111111111111111111111111111111111|CI gate|release / Gate|0
no-checks|commit|1111111111111111111111111111111111111111|||1
commit-not-found|commit|1111111111111111111111111111111111111111|||1
paged-failure|commit|1111111111111111111111111111111111111111|CI gate||1
paged-required|commit|1111111111111111111111111111111111111111|CI gate||0
merged-pr-pass|merged-pr|2222222222222222222222222222222222222222|CI gate||0
no-pr-for-sha|merged-pr|2222222222222222222222222222222222222222|||1
merged-pr-head-failed|merged-pr|2222222222222222222222222222222222222222|CI gate||1
pass-commit|commit|1111111111111111111111111111111111111111111111111111111111111111|CI gate||0
bad-sha|commit|abc|||2
bad-sha|commit|11111111111111111111111111111111111111111111111111|||2
bad-mode|tag|1111111111111111111111111111111111111111|||2'

self_test() {
  local fixtures="$HERE/tests/fixtures" tmp failed=0 total=0 name c_mode c_sha required ignore want got
  tmp="$(mktemp -d)"
  while IFS='|' read -r name c_mode c_sha required ignore want; do
    total=$((total + 1))
    got=0
    : >"$tmp/summary"
    GATE_FIXTURE="$fixtures/$name.json" SHA="$c_sha" MODE="$c_mode" GITHUB_REPOSITORY="example/repo" \
      REQUIRED_CHECKS="${required//;/$'\n'}" IGNORE_CHECKS="${ignore//;/$'\n'}" \
      GITHUB_STEP_SUMMARY="$tmp/summary" GITHUB_OUTPUT="$tmp/output" GH_TOKEN="" \
      bash "$HERE/gate.sh" >"$tmp/log" 2>&1 || got=$?
    if [ "$got" = "$want" ]; then
      printf '  ok    %-24s exit %s\n' "$name" "$got"
    else
      failed=$((failed + 1))
      printf '  FAIL  %-24s exit %s, want %s\n' "$name" "$got" "$want"
      sed 's/^/        /' "$tmp/log"
    fi
  done <<<"$SELF_TEST_CASES"
  rm -f "$tmp/summary" "$tmp/output" "$tmp/log"
  rmdir "$tmp"
  printf 'self-test: %d/%d passed\n' "$((total - failed))" "$total"
  [ "$failed" -eq 0 ]
}

if [ "${1:-}" = "--self-test" ]; then
  self_test
  exit
fi
run_gate
