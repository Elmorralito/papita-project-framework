#!/usr/bin/env bats

setup() {
  ROOT="$BATS_TEST_TMPDIR/root"
  ALLOW="$BATS_TEST_TMPDIR/allow"
  LOCK="$BATS_TEST_TMPDIR/lock"
  BIN="$BATS_TEST_TMPDIR/bin"
  mkdir -p "$ROOT" "$ALLOW" "$LOCK" "$BIN"
  cp "$BATS_TEST_DIRNAME/fake-docker" "$BIN/docker"
  chmod +x "$BIN/docker"
  printf 'registry_prefix=ghcr.io/example/\n' >"$ALLOW/demo.prod"
  export PATH="$BIN:$PATH"
  export DOCKER=docker
  export PAPITA_COMPOSE_ROOT="$ROOT"
  export PAPITA_ALLOWLIST_DIR="$ALLOW"
  export PAPITA_LOCK_DIR="$LOCK"
  export PAPITA_COMPOSE_ENV_FILE="$BATS_TEST_TMPDIR/compose.env"
  export PAPITA_FAKE_DOCKER_LOG="$BATS_TEST_TMPDIR/docker.log"
  unset PAPITA_FAKE_DOCKER_STAMP || true
  SCRIPT="$BATS_TEST_DIRNAME/../papita-compose-reconcile.sh"
}

digest() {
  python3 - <<'PY'
print("sha256:" + "ab" * 32)
PY
}

make_bundle() {
  local dest="$1" image="$2" privileged="${3:-false}"
  mkdir -p "$dest"
  cat >"$dest/compose.merged.yaml" <<EOF
services:
  api:
    image: ${image}
    privileged: ${privileged}
  migrate:
    image: ${image}
    profiles: [migrate]
EOF
  cat >"$dest/images.override.yaml" <<EOF
services:
  api:
    image: ${image}
  migrate:
    image: ${image}
EOF
  python3 - "$dest" <<'PY'
import hashlib, json, sys
from pathlib import Path
root = Path(sys.argv[1])
files = {}
for name in ("compose.merged.yaml", "images.override.yaml"):
    files[name] = hashlib.sha256((root / name).read_bytes()).hexdigest()
manifest = {
    "client_id": "demo",
    "env": "prod",
    "revision": "rev1",
    "wait_timeout": "30s",
    "migrate_service": "migrate",
    "files": files,
}
(root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
PY
}

pack() {
  tar -C "$1" -cf - .
}

@test "deploy succeeds and writes deployed.json" {
  bundle="$BATS_TEST_TMPDIR/bundle"
  make_bundle "$bundle" "ghcr.io/example/demo-api:1.0.0@$(digest)"
  run bash -c "pack() { tar -C '$bundle' -cf - .; }; pack | '$SCRIPT' deploy demo prod rev1"
  [ "$status" -eq 0 ]
  [ -f "$ROOT/demo/prod/deployed.json" ]
  run "$SCRIPT" status demo prod
  [ "$status" -eq 0 ]
  [[ "$output" == *'"revision": "rev1"'* ]]
}

@test "bad checksum is rejected" {
  bundle="$BATS_TEST_TMPDIR/bundle"
  make_bundle "$bundle" "ghcr.io/example/demo-api:1.0.0@$(digest)"
  echo tamper >>"$bundle/compose.merged.yaml"
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy demo prod rev1"
  [ "$status" -ne 0 ]
}

@test "policy violation is rejected" {
  bundle="$BATS_TEST_TMPDIR/bundle"
  make_bundle "$bundle" "ghcr.io/example/demo-api:1.0.0@$(digest)" true
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy demo prod rev1"
  [ "$status" -ne 0 ]
}

@test "unallowlisted app is rejected" {
  bundle="$BATS_TEST_TMPDIR/bundle"
  make_bundle "$bundle" "ghcr.io/example/demo-api:1.0.0@$(digest)"
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy other prod rev1"
  [ "$status" -ne 0 ]
}

@test "held lock fails fast" {
  mkdir -p "$LOCK"
  exec 8>"$LOCK/demo-prod.lock"
  flock -n 8
  bundle="$BATS_TEST_TMPDIR/bundle"
  make_bundle "$bundle" "ghcr.io/example/demo-api:1.0.0@$(digest)"
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy demo prod rev1"
  [ "$status" -ne 0 ]
}

@test "migrate failure rolls back when a previous release exists" {
  bundle="$BATS_TEST_TMPDIR/bundle"
  make_bundle "$bundle" "ghcr.io/example/demo-api:1.0.0@$(digest)"
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy demo prod rev1"
  [ "$status" -eq 0 ]
  python3 - "$bundle" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1]) / "manifest.json"
doc = json.loads(p.read_text())
doc["revision"] = "rev2"
p.write_text(json.dumps(doc))
PY
  export PAPITA_FAKE_DOCKER=migrate-fail
  export PAPITA_FAKE_DOCKER_STAMP="$BATS_TEST_TMPDIR/migrate.stamp"
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy demo prod rev2"
  [ "$status" -ne 0 ]
  run "$SCRIPT" status demo prod
  [[ "$output" == *'"revision": "rev1"'* ]]
}

@test "wait timeout rolls back" {
  bundle="$BATS_TEST_TMPDIR/bundle"
  make_bundle "$bundle" "ghcr.io/example/demo-api:1.0.0@$(digest)"
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy demo prod rev1"
  [ "$status" -eq 0 ]
  python3 - "$bundle" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1]) / "manifest.json"
doc = json.loads(p.read_text())
doc["revision"] = "rev2"
p.write_text(json.dumps(doc))
PY
  export PAPITA_FAKE_DOCKER=wait-timeout
  export PAPITA_FAKE_DOCKER_STAMP="$BATS_TEST_TMPDIR/wait.stamp"
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy demo prod rev2"
  [ "$status" -ne 0 ]
}

@test "first deploy has no previous release" {
  bundle="$BATS_TEST_TMPDIR/bundle"
  make_bundle "$bundle" "ghcr.io/example/demo-api:1.0.0@$(digest)"
  export PAPITA_FAKE_DOCKER=wait-timeout
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy demo prod rev1"
  [ "$status" -ne 0 ]
  [ ! -f "$ROOT/demo/prod/deployed.json" ]
}

@test "unknown command is rejected" {
  run "$SCRIPT" sync demo prod
  [ "$status" -ne 0 ]
}

@test "passes --env-file when PAPITA_COMPOSE_ENV_FILE exists" {
  printf 'FRONTEND_BIND_HOST=192.0.2.64\n' >"$PAPITA_COMPOSE_ENV_FILE"
  bundle="$BATS_TEST_TMPDIR/bundle"
  make_bundle "$bundle" "ghcr.io/example/demo-api:1.0.0@$(digest)"
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy demo prod rev1"
  [ "$status" -eq 0 ]
  grep -Fq -- "--env-file $PAPITA_COMPOSE_ENV_FILE" "$PAPITA_FAKE_DOCKER_LOG"
}

@test "omits --env-file when PAPITA_COMPOSE_ENV_FILE is absent" {
  rm -f "$PAPITA_COMPOSE_ENV_FILE"
  bundle="$BATS_TEST_TMPDIR/bundle"
  make_bundle "$bundle" "ghcr.io/example/demo-api:1.0.0@$(digest)"
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy demo prod rev1"
  [ "$status" -eq 0 ]
  ! grep -Fq -- "--env-file" "$PAPITA_FAKE_DOCKER_LOG"
}

rehash_compose() {
  python3 - "$1" <<'PY'
import hashlib, json, sys
from pathlib import Path
root = Path(sys.argv[1])
m = json.loads((root / "manifest.json").read_text())
m["files"]["compose.merged.yaml"] = hashlib.sha256((root / "compose.merged.yaml").read_bytes()).hexdigest()
(root / "manifest.json").write_text(json.dumps(m))
PY
}

@test "path traversal revision is rejected" {
  bundle="$BATS_TEST_TMPDIR/bundle"
  make_bundle "$bundle" "ghcr.io/example/demo-api:1.0.0@$(digest)"
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy demo prod '..'"
  [ "$status" -ne 0 ]
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy demo prod '.'"
  [ "$status" -ne 0 ]
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy demo prod 'rev..1'"
  [ "$status" -ne 0 ]
}

@test "empty registry_prefix fails closed" {
  printf 'registry_prefix=\n' >"$ALLOW/demo.prod"
  bundle="$BATS_TEST_TMPDIR/bundle"
  make_bundle "$bundle" "ghcr.io/example/demo-api:1.0.0@$(digest)"
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy demo prod rev1"
  [ "$status" -ne 0 ]
}

@test "non-slash registry_prefix is rejected" {
  printf 'registry_prefix=ghcr.io/example\n' >"$ALLOW/demo.prod"
  bundle="$BATS_TEST_TMPDIR/bundle"
  make_bundle "$bundle" "ghcr.io/example/demo-api:1.0.0@$(digest)"
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy demo prod rev1"
  [ "$status" -ne 0 ]
}

@test "symlink in tar bundle is rejected" {
  bundle="$BATS_TEST_TMPDIR/bundle"
  make_bundle "$bundle" "ghcr.io/example/demo-api:1.0.0@$(digest)"
  ln -s /etc/passwd "$bundle/evil-link"
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy demo prod rev1"
  [ "$status" -ne 0 ]
}

@test "arbitrary host bind mount is rejected" {
  bundle="$BATS_TEST_TMPDIR/bundle"
  make_bundle "$bundle" "ghcr.io/example/demo-api:1.0.0@$(digest)"
  cat >>"$bundle/compose.merged.yaml" <<'EOF'
    volumes:
      - /:/host
EOF
  rehash_compose "$bundle"
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy demo prod rev1"
  [ "$status" -ne 0 ]
}

@test "interpolated volume source is rejected" {
  bundle="$BATS_TEST_TMPDIR/bundle"
  make_bundle "$bundle" "ghcr.io/example/demo-api:1.0.0@$(digest)"
  cat >>"$bundle/compose.merged.yaml" <<'EOF'
    volumes:
      - $HOST_ROOT:/host
EOF
  rehash_compose "$bundle"
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy demo prod rev1"
  [ "$status" -ne 0 ]
}

@test "cap_add is rejected" {
  bundle="$BATS_TEST_TMPDIR/bundle"
  make_bundle "$bundle" "ghcr.io/example/demo-api:1.0.0@$(digest)"
  cat >>"$bundle/compose.merged.yaml" <<'EOF'
    cap_add: [SYS_ADMIN]
EOF
  rehash_compose "$bundle"
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy demo prod rev1"
  [ "$status" -ne 0 ]
}

@test "host env_file is rejected" {
  bundle="$BATS_TEST_TMPDIR/bundle"
  make_bundle "$bundle" "ghcr.io/example/demo-api:1.0.0@$(digest)"
  cat >>"$bundle/compose.merged.yaml" <<'EOF'
    env_file:
      - /etc/shadow
EOF
  rehash_compose "$bundle"
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy demo prod rev1"
  [ "$status" -ne 0 ]
}

@test "flag-like migrate_service is rejected" {
  bundle="$BATS_TEST_TMPDIR/bundle"
  make_bundle "$bundle" "ghcr.io/example/demo-api:1.0.0@$(digest)"
  python3 - "$bundle" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
m = json.loads((root / "manifest.json").read_text())
m["migrate_service"] = "--entrypoint=sh"
(root / "manifest.json").write_text(json.dumps(m))
PY
  run bash -c "tar -C '$bundle' -cf - . | '$SCRIPT' deploy demo prod rev1"
  [ "$status" -ne 0 ]
}
