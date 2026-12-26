#!/usr/bin/env bash
# Portable runner for the reconcile cases when bats is not installed.
set -euo pipefail

here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
script="$here/../papita-compose-reconcile.sh"
work="$(mktemp -d "${TMPDIR:-/tmp}/papita-reconcile-test.XXXXXX")"
trap 'rm -rf -- "$work"' EXIT

fail() { echo "FAIL: $*" >&2; exit 1; }
pass() { echo "ok: $*"; }

digest="sha256:$(python3 -c 'print("ab"*32)')"
image="ghcr.io/example/demo-api:1.0.0@${digest}"

setup_env() {
  rm -rf -- "${work:?}/root" "${work:?}/allow" "${work:?}/lock" "${work:?}/bin"
  mkdir -p "$work/root" "$work/allow" "$work/lock" "$work/bin"
  cp "$here/fake-docker" "$work/bin/docker"
  chmod +x "$work/bin/docker"
  printf 'registry_prefix=ghcr.io/example/\n' >"$work/allow/demo.prod"
  export PATH="$work/bin:$PATH"
  export DOCKER=docker
  export PAPITA_COMPOSE_ROOT="$work/root"
  export PAPITA_ALLOWLIST_DIR="$work/allow"
  export PAPITA_LOCK_DIR="$work/lock"
  export PAPITA_FAKE_DOCKER=ok
  unset PAPITA_FAKE_DOCKER_STAMP || true
  export PAPITA_FAKE_DOCKER_LOG="$work/docker.log"
}

make_bundle() {
  local dest="$1" img="$2" privileged="${3:-false}" rev="${4:-rev1}"
  rm -rf -- "$dest"
  mkdir -p "$dest"
  cat >"$dest/compose.merged.yaml" <<EOF
services:
  api:
    image: ${img}
    privileged: ${privileged}
  migrate:
    image: ${img}
    profiles: [migrate]
EOF
  cat >"$dest/images.override.yaml" <<EOF
services:
  api:
    image: ${img}
  migrate:
    image: ${img}
EOF
  python3 - "$dest" "$rev" <<'PY'
import hashlib, json, sys
from pathlib import Path
root = Path(sys.argv[1])
files = {name: hashlib.sha256((root / name).read_bytes()).hexdigest()
         for name in ("compose.merged.yaml", "images.override.yaml")}
manifest = {
    "client_id": "demo",
    "env": "prod",
    "revision": sys.argv[2],
    "wait_timeout": "30s",
    "migrate_service": "migrate",
    "files": files,
}
(root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
PY
}

deploy_bundle() {
  tar -C "$1" -cf - . | "$script" deploy "$2" "$3" "$4"
}

assert_project() {
  grep -q -- '-p demo-prod' "$work/docker.log" || fail "compose project is not demo-prod"
}

setup_env
make_bundle "$work/bundle" "$image"
deploy_bundle "$work/bundle" demo prod rev1
[[ -f "$work/root/demo/prod/deployed.json" ]] || fail "deployed.json missing"
"$script" status demo prod | grep -q '"revision": "rev1"' || fail "status revision"
assert_project
pass "deploy succeeds"

setup_env
make_bundle "$work/bundle" "$image"
echo tamper >>"$work/bundle/compose.merged.yaml"
if deploy_bundle "$work/bundle" demo prod rev1; then fail "bad checksum accepted"; fi
pass "bad checksum rejected"

setup_env
make_bundle "$work/bundle" "$image" true
if deploy_bundle "$work/bundle" demo prod rev1; then fail "privileged accepted"; fi
pass "policy violation rejected"

setup_env
make_bundle "$work/bundle" "$image"
if deploy_bundle "$work/bundle" other prod rev1; then fail "unallowlisted accepted"; fi
pass "allowlist enforced"

setup_env
make_bundle "$work/bundle" "$image"
mkdir -p "$work/lock"
exec 8>"$work/lock/demo-prod.lock"
flock -n 8
if deploy_bundle "$work/bundle" demo prod rev1; then fail "held lock accepted"; fi
pass "held lock fails fast"
exec 8>&-

setup_env
make_bundle "$work/bundle" "$image"
deploy_bundle "$work/bundle" demo prod rev1
make_bundle "$work/bundle" "$image" false rev2
export PAPITA_FAKE_DOCKER=migrate-fail
export PAPITA_FAKE_DOCKER_STAMP="$work/migrate.stamp"
if deploy_bundle "$work/bundle" demo prod rev2; then fail "migrate failure accepted"; fi
"$script" status demo prod | grep -q '"revision": "rev1"' || fail "migrate rollback lost previous"
[[ ! -d "$work/root/demo/prod/releases/rev2" ]] || fail "failed migrate left rev2"
pass "migrate failure rolls back"

setup_env
make_bundle "$work/bundle" "$image"
deploy_bundle "$work/bundle" demo prod rev1
make_bundle "$work/bundle" "$image" false rev2
export PAPITA_FAKE_DOCKER=wait-timeout
export PAPITA_FAKE_DOCKER_STAMP="$work/wait.stamp"
if deploy_bundle "$work/bundle" demo prod rev2; then fail "wait timeout accepted"; fi
"$script" status demo prod | grep -q '"revision": "rev1"' || fail "wait timeout lost previous"
[[ ! -d "$work/root/demo/prod/releases/rev2" ]] || fail "failed wait left rev2 running on disk"
grep -q -- 'compose -p demo-prod .* down' "$work/docker.log" || fail "failed wait did not down the project"
pass "wait timeout rolls back path"

setup_env
make_bundle "$work/bundle" "$image"
export PAPITA_FAKE_DOCKER=wait-timeout
if deploy_bundle "$work/bundle" demo prod rev1; then fail "first deploy timeout accepted"; fi
[[ ! -f "$work/root/demo/prod/deployed.json" ]] || fail "first deploy wrote deployed.json"
pass "first deploy with no previous release"

setup_env
make_bundle "$work/bundle" "$image"
deploy_bundle "$work/bundle" demo prod rev1
make_bundle "$work/bundle" "$image" false rev2
deploy_bundle "$work/bundle" demo prod rev2
# Make rev1 look newer so mtime rollback would pick the wrong dir.
touch "$work/root/demo/prod/releases/rev1"
"$script" rollback demo prod
"$script" status demo prod | grep -q '"revision": "rev1"' || fail "rollback used mtime instead of previous_revision"
pass "rollback uses previous_revision"

setup_env
make_bundle "$work/bundle" "$image"
deploy_bundle "$work/bundle" demo prod rev1
export PAPITA_FAKE_DOCKER=drift-stateless
"$script" check demo prod || fail "stateless drift was not restored"
grep -q -- 'compose -p demo-prod .* up' "$work/docker.log" || fail "stateless drift did not re-up"
pass "stateless drift auto-corrects"

setup_env
make_bundle "$work/bundle" "$image"
img="$image"
cat >"$work/bundle/compose.merged.yaml" <<EOF
services:
  api:
    image: ${img}
    privileged: false
  redis:
    image: ${img}
  migrate:
    image: ${img}
    profiles: [migrate]
EOF
cat >"$work/bundle/images.override.yaml" <<EOF
services:
  api:
    image: ${img}
  redis:
    image: ${img}
  migrate:
    image: ${img}
EOF
python3 - "$work/bundle" <<'PY'
import hashlib, json, sys
from pathlib import Path
root = Path(sys.argv[1])
files = {name: hashlib.sha256((root / name).read_bytes()).hexdigest()
         for name in ("compose.merged.yaml", "images.override.yaml")}
manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
manifest["files"] = files
(root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
PY
deploy_bundle "$work/bundle" demo prod rev1
export PAPITA_FAKE_DOCKER=drift-redis
if "$script" check demo prod; then fail "redis drift was restored"; fi
pass "stateful drift is reported and not auto-corrected"

setup_env
if "$script" sync demo prod; then fail "unknown command accepted"; fi
pass "unknown command rejected"

echo "compose-reconcile tests passed"
