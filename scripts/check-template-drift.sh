#!/usr/bin/env bash
# Regenerate examples/minimal-app from template/ and fail when the committed example differs.
#
# Usage: scripts/check-template-drift.sh           check (CI and local)
#        scripts/check-template-drift.sh --update  rewrite examples/minimal-app from the template
#
# Needs copier on PATH (scripts/template-drift.requirements.txt pins it). The render goes to
# .tmp/drift-render, which sits exactly two levels below the repository root like examples/minimal-app:
# framework_root is a relative path, so the depth must match. The answers are the example's definition.
set -euo pipefail

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
example="$root/examples/minimal-app"
render="$root/.tmp/drift-render"
mode="${1:-check}"

fail() {
  echo "::error::template drift: $1" >&2
  exit 1
}

case "$mode" in
  check | --update) ;;
  *) fail "usage: $0 [--update]" ;;
esac
command -v copier >/dev/null 2>&1 || fail "copier is not on PATH"

# The template's chart schema is a copy of the library example's; they must stay byte-identical.
cmp -s "$root/charts/papita-app-example/values.schema.json" "$root/template/deploy/chart/values.schema.json" ||
  fail "template/deploy/chart/values.schema.json differs from charts/papita-app-example/values.schema.json"

# Only ever remove the render directory this script owns.
if [ -e "$render" ]; then
  [ "$render" = "$root/.tmp/drift-render" ] || fail "refusing to clear $render"
  rm -rf -- "$render"
fi
mkdir -p "$root/.tmp"

# Latest tag would hide unreleased template edits; HEAD is the checkout under test.
copier copy --defaults --quiet --vcs-ref HEAD \
  --data project_name="Minimal App" \
  --data owner=example-org \
  --data strictness=strict \
  --data framework_commit=0000000000000000000000000000000000000000 \
  --data use_postgres=false \
  --data use_redis=false \
  --data frontend_profile=none \
  --data deploy_target=compose-pve \
  --data framework_root=../.. \
  "$root" "$render"

# The source is a local checkout and the commit changes on every push, so neither belongs in the
# committed answers. The example records the published source instead.
answers="$render/.copier-answers.yml"
[ -f "$answers" ] || fail "copier wrote no answers file"
awk '
  /^_commit:/ { next }
  /^_src_path:/ { print "_src_path: gh:Elmorralito/papita-project-framework"; next }
  { print }
' "$answers" >"$answers.tmp"
mv -- "$answers.tmp" "$answers"

if [ "$mode" = --update ]; then
  [ "$example" = "$root/examples/minimal-app" ] || fail "refusing to replace $example"
  if [ -e "$example" ]; then rm -rf -- "$example"; fi
  cp -R "$render" "$example"
  echo "examples/minimal-app regenerated from template/"
  exit 0
fi

[ -d "$example" ] || fail "examples/minimal-app is missing; run scripts/check-template-drift.sh --update"
if ! diff -ru -- "$example" "$render"; then
  fail "examples/minimal-app differs from template/; run scripts/check-template-drift.sh --update and commit the result"
fi
echo "examples/minimal-app matches template/"
