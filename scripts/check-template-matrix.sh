#!/usr/bin/env bash
# Render template/ for the answer sets that examples/minimal-app does not cover and check each render.
#
# Usage: scripts/check-template-matrix.sh
#
# check-template-drift.sh only renders one answer set (no PostgreSQL, no Redis, no frontend, strict), so
# the frontend profiles, the migrations, Redis, single-owner tenancy and the lite profile would first
# fail in somebody's new project. This script renders them and, without network access or a lock file,
# checks that every render:
#   * has no leftover template syntax or .jinja files;
#   * parses: Python (ast), YAML, JSON and TOML;
#   * has the files and workflow jobs its answers imply, and none of the files they exclude;
#   * lints and renders its Helm chart for every overlay (when helm is on PATH; REQUIRE_HELM=true makes
#     a missing helm an error, as in CI).
#
# Needs copier on PATH (scripts/template-drift.requirements.txt pins it). Renders go to
# .tmp/matrix-<name>, two levels below the repository root like the drift render, so framework_root
# stays ../..
set -euo pipefail

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
tmp="$root/.tmp"

fail() {
  echo "::error::template matrix: $1" >&2
  exit 1
}

command -v copier >/dev/null 2>&1 || fail "copier is not on PATH"

# The checks need PyYAML, which copier already depends on: use the interpreter copier runs under.
copier_bin="$(readlink -f -- "$(command -v copier)")"
py="$(head -n 1 -- "$copier_bin" | sed -n 's/^#! *//p')"
if [ ! -x "$py" ] || ! "$py" -c 'import yaml, tomllib' >/dev/null 2>&1; then
  fail "cannot find a Python 3.11+ with PyYAML next to copier ($copier_bin)"
fi

have_helm=false
if command -v helm >/dev/null 2>&1; then
  have_helm=true
elif [ "${REQUIRE_HELM:-false}" = true ]; then
  fail "helm is not on PATH and REQUIRE_HELM=true"
fi

check_syntax() {
  "$py" - "$1" <<'PY'
import ast
import json
import sys
import tomllib
from pathlib import Path

import yaml

root = Path(sys.argv[1])
errors: list[str] = []
for path in sorted(p for p in root.rglob("*") if p.is_file()):
    rel = path.relative_to(root)
    parts = rel.parts
    if ".git" in parts or parts[:3] == ("deploy", "chart", "charts"):
        continue
    if path.suffix == ".jinja" or any("{{" in part or "{%" in part for part in parts):
        errors.append(f"{rel}: not rendered")
        continue
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        continue
    if "{%" in text:
        errors.append(f"{rel}: leftover template syntax")
    try:
        if path.suffix == ".py":
            ast.parse(text, filename=str(rel))
        elif path.suffix in {".yml", ".yaml"} and parts[:3] != ("deploy", "chart", "templates"):
            list(yaml.safe_load_all(text))
        elif path.suffix == ".json":
            json.loads(text)
        elif path.suffix == ".toml":
            tomllib.loads(text)
    except Exception as exc:  # noqa: BLE001 - report every broken file, not just the first
        errors.append(f"{rel}: {type(exc).__name__}: {exc}")
for error in errors:
    print(f"::error::{error}")
sys.exit(1 if errors else 0)
PY
}

check_helm() {
  local dir="$1" overlay
  local -a sets=("" "dev" "preprod" "prod")
  (
    cd -- "$dir"
    helm dependency build deploy/chart >/dev/null
    for overlay in "${sets[@]}"; do
      args=(--values deploy/chart/values.yaml)
      [ -z "$overlay" ] || args+=(--values "deploy/chart/values.$overlay.yaml")
      [ ! -f "deploy/chart/values.$overlay.image.yaml" ] || args+=(--values "deploy/chart/values.$overlay.image.yaml")
      helm lint --strict --namespace ci --kube-version 1.33.0 "${args[@]}" deploy/chart >/dev/null
      helm template ci deploy/chart --namespace ci --kube-version 1.33.0 "${args[@]}" >/dev/null
    done
  )
}

# expect <dir> file|nofile <path> | text|notext <path> <fixed string>
expect() {
  local dir="$1" kind="$2" path="$3" needle="${4:-}"
  case "$kind" in
    file) [ -f "$dir/$path" ] || fail "$(basename "$dir"): expected $path" ;;
    nofile) [ ! -e "$dir/$path" ] || fail "$(basename "$dir"): unexpected $path" ;;
    text) grep -qF -- "$needle" "$dir/$path" || fail "$(basename "$dir"): $path lacks '$needle'" ;;
    notext) ! grep -qF -- "$needle" "$dir/$path" || fail "$(basename "$dir"): $path has '$needle'" ;;
    *) fail "unknown expectation $kind" ;;
  esac
}

render() {
  local name="$1"
  shift
  local dir="$tmp/matrix-$name"
  [ "$dir" = "$tmp/matrix-$name" ] && [ -n "$name" ] || fail "refusing to clear $dir"
  rm -rf -- "$dir"
  mkdir -p "$tmp"
  copier copy --defaults --quiet --vcs-ref HEAD \
    --data owner=example-org \
    --data framework_root=../.. \
    --data framework_commit=0000000000000000000000000000000000000000 \
    "$@" "$root" "$dir"
  check_syntax "$dir" || fail "$name: render does not parse"
  # template/.gitignore once hid this file from git, so no generated app received it.
  expect "$dir" file .env.example
  expect "$dir" file .gitignore
  if [ -d "$dir/deploy/chart" ] && [ "$have_helm" = true ]; then
    check_helm "$dir" || fail "$name: helm lint or template failed"
  fi
  if [ -f "$dir/.papita/compose.yaml" ]; then
    expect "$dir" file deploy/compose/compose.deploy.yaml
    expect "$dir" file deploy/compose/images.prod.yaml
    expect "$dir" nofile deploy/chart
    expect "$dir" nofile .papita/helm.yaml
  fi
  echo "$name: ok"
}

# 1. Next.js BFF, PostgreSQL, multi-tenant, strict.
render next-pg-multi \
  --data project_name="Next Pg" --data strictness=strict --data frontend_profile=next-bff \
  --data use_postgres=true --data tenancy=multi --data use_redis=false \
  --data deploy_target=compose-pve
dir="$tmp/matrix-next-pg-multi"
expect "$dir" file frontend/src/proxy.ts
expect "$dir" nofile frontend/nginx/nginx.conf
expect "$dir" file backend/alembic.ini
expect "$dir" file backend/src/next_pg/migrations/versions/0001_app_role.py
expect "$dir" text backend/src/next_pg/infrastructure/database.py "TenancyMode.MULTI"
expect "$dir" text .github/workflows/ci.yml "trivy:"
expect "$dir" text .github/workflows/ci.yml "frontend-quality:"
expect "$dir" text backend/pyproject.toml "[tool.interrogate]"

# 2. Vite SPA, PostgreSQL, single owner, Redis, strict.
render vite-pg-single-redis \
  --data project_name="Vite Pg" --data strictness=strict --data frontend_profile=vite-spa \
  --data use_postgres=true --data tenancy=single_owner --data use_redis=true \
  --data deploy_target=compose-pve
dir="$tmp/matrix-vite-pg-single-redis"
expect "$dir" file frontend/nginx/nginx.conf
expect "$dir" nofile frontend/src/proxy.ts
expect "$dir" file backend/alembic.ini
expect "$dir" text backend/src/vite_pg/infrastructure/database.py "TenancyMode.SINGLE_OWNER"
expect "$dir" text backend/pyproject.toml "redis"
expect "$dir" text .github/workflows/ci.yml "dockerfiles:"

# 3. Lite profile, Redis only, no frontend.
render lite-redis \
  --data project_name="Lite Redis" --data strictness=lite --data frontend_profile=none \
  --data use_postgres=false --data use_redis=true \
  --data deploy_target=compose-pve

# 4. Helm remains opt-in.
render helm-opt-in \
  --data project_name="Helm Opt" --data strictness=lite --data frontend_profile=none \
  --data use_postgres=false --data use_redis=false \
  --data deploy_target=helm
dir="$tmp/matrix-helm-opt-in"
expect "$dir" file .papita/helm.yaml
expect "$dir" file deploy/chart/Chart.yaml
expect "$dir" nofile .papita/compose.yaml
expect "$dir" nofile deploy/compose
dir="$tmp/matrix-lite-redis"
expect "$dir" nofile frontend
expect "$dir" nofile backend/alembic.ini
expect "$dir" text .copier-answers.yml "strictness: lite"
expect "$dir" notext .github/workflows/ci.yml "trivy"
expect "$dir" notext .github/workflows/ci.yml "hadolint"
expect "$dir" notext .github/workflows/ci.yml "requirements"
expect "$dir" notext .github/workflows/ci.yml "interrogate"
expect "$dir" text .github/workflows/ci.yml "secret-scan:"
expect "$dir" text .github/workflows/ci.yml "backend-tests:"
expect "$dir" notext backend/pyproject.toml "interrogate"
expect "$dir" text backend/pyproject.toml "strict = false"

echo "template matrix: all renders pass"
