#!/usr/bin/env bash
# Guest-side Compose reconcile. Hub installs a pinned copy; ForceCommand only accepts
# deploy, status, rollback and check. Bundle tar arrives on stdin for deploy.
set -euo pipefail

readonly ROOT="${PAPITA_COMPOSE_ROOT:-/srv/papita}"
readonly ALLOW_DIR="${PAPITA_ALLOWLIST_DIR:-/etc/papita/compose-apps.d}"
readonly KEEP="${PAPITA_KEEP_RELEASES:-5}"
readonly DOCKER_BIN="${DOCKER:-docker}"
readonly LOCK_DIR="${PAPITA_LOCK_DIR:-/run/papita}"
readonly ENV_FILE="${PAPITA_COMPOSE_ENV_FILE:-/etc/papita/compose.env}"

die() {
  echo "papita-compose-reconcile: $*" >&2
  exit 1
}

need() {
  command -v "$1" >/dev/null 2>&1 || die "missing command: $1"
}

valid_label() {
  [[ "$1" =~ ^[a-z][a-z0-9-]{0,39}$ ]]
}

valid_rev() {
  [[ "$1" =~ ^[A-Za-z0-9._-]{1,64}$ ]]
}

app_dir() {
  printf '%s/%s/%s' "$ROOT" "$1" "$2"
}

project_name() {
  printf '%s-%s' "$1" "$2"
}

allowlisted() {
  local app="$1" env="$2"
  [[ -f "${ALLOW_DIR}/${app}.${env}" || -f "${ALLOW_DIR}/${app}-${env}" ]]
}

allow_prefix() {
  local app="$1" env="$2" file=""
  if [[ -f "${ALLOW_DIR}/${app}.${env}" ]]; then
    file="${ALLOW_DIR}/${app}.${env}"
  elif [[ -f "${ALLOW_DIR}/${app}-${env}" ]]; then
    file="${ALLOW_DIR}/${app}-${env}"
  fi
  if [[ -n "$file" ]]; then
    awk -F= '/^registry_prefix=/ { print substr($0, 17); exit }' "$file"
  fi
}

compose() {
  local project="$1" dir="$2"
  shift 2
  local -a env_args=()
  if [[ -f "$ENV_FILE" ]]; then
    env_args=(--env-file "$ENV_FILE")
  fi
  "$DOCKER_BIN" compose \
    -p "$project" \
    --project-directory "$dir" \
    "${env_args[@]}" \
    -f "$dir/compose.merged.yaml" \
    -f "$dir/images.override.yaml" \
    "$@"
}

verify_manifest() {
  local bundle="$1"
  python3 - "$bundle" <<'PY'
import hashlib, json, sys
from pathlib import Path

root = Path(sys.argv[1])
manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
files = manifest.get("files") or {}
if not isinstance(files, dict) or not files:
    raise SystemExit("manifest.json has no files map")
for rel, expected in files.items():
    path = root / rel
    if not path.is_file():
        raise SystemExit(f"missing bundle file: {rel}")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != str(expected).removeprefix("sha256:"):
        raise SystemExit(f"checksum mismatch: {rel}")
print(manifest.get("wait_timeout") or "120s")
print(manifest.get("migrate_service") or "migrate")
print(manifest.get("revision") or "")
PY
}

policy_check() {
  local bundle="$1" prefix="$2"
  PREFIX="$prefix" python3 - "$bundle" <<'PY'
import os, re, sys
from pathlib import Path

try:
    import yaml
except ImportError as exc:
    raise SystemExit("python3 yaml is required for image policy") from exc

root = Path(sys.argv[1])
prefix = os.environ.get("PREFIX") or ""
pinned = re.compile(r"^.+:[^@\s]+@sha256:[a-f0-9]{64}$")
docs = []
for name in ("compose.merged.yaml", "images.override.yaml"):
    docs.append(yaml.safe_load((root / name).read_text(encoding="utf-8")) or {})

def services(doc):
    raw = doc.get("services") or {}
    return raw if isinstance(raw, dict) else {}

merged = {}
for doc in docs:
    for name, svc in services(doc).items():
        if not isinstance(svc, dict):
            raise SystemExit(f"service {name} is not a mapping")
        merged.setdefault(name, {}).update(svc)

if not merged:
    raise SystemExit("bundle has no services")

for name, svc in merged.items():
    image = svc.get("image")
    if not isinstance(image, str) or not pinned.fullmatch(image):
        raise SystemExit(f"{name}: image must be digest-pinned")
    if prefix and not image.startswith(prefix):
        raise SystemExit(f"{name}: image must start with {prefix}")
    if svc.get("privileged") is True:
        raise SystemExit(f"{name}: privileged is not allowed")
    if svc.get("network_mode") == "host" or svc.get("pid") == "host" or svc.get("ipc") == "host":
        raise SystemExit(f"{name}: host namespaces are not allowed")
    for vol in svc.get("volumes") or []:
        text = vol if isinstance(vol, str) else str((vol or {}).get("source") or "")
        if "docker.sock" in text:
            raise SystemExit(f"{name}: docker.sock must not be mounted")
PY
}

write_deployed() {
  local dir="$1" rev="$2" previous="${3:-}"
  python3 - "$dir" "$rev" "$previous" <<'PY'
import json, sys
from datetime import datetime, timezone
from pathlib import Path

release = Path(sys.argv[1])
rev = sys.argv[2]
previous = sys.argv[3]
manifest = json.loads((release / "manifest.json").read_text(encoding="utf-8"))
payload = {
    "revision": rev,
    "previous_revision": previous,
    "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "files": manifest.get("files") or {},
}
(release.parent.parent / "deployed.json").write_text(
    json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
)
PY
}

current_rev() {
  local base="$1"
  if [[ -L "$base/current" ]]; then
    basename "$(readlink "$base/current")"
  fi
}

previous_rev() {
  local base="$1" prev=""
  if [[ -f "$base/deployed.json" ]]; then
    prev="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("previous_revision") or "")' "$base/deployed.json")"
  fi
  if [[ -z "$prev" && -L "$base/previous" ]]; then
    prev="$(basename "$(readlink "$base/previous")")"
  fi
  printf '%s' "$prev"
}

down_project() {
  local project="$1" dir="$2"
  if [[ -f "$dir/compose.merged.yaml" && -f "$dir/images.override.yaml" ]]; then
    compose "$project" "$dir" down --remove-orphans >/dev/null || true
  fi
}

# Leftover projects from the old per-revision naming (rev1, rev2, ...).
down_legacy_project() {
  local rel="$1" dir="$2"
  down_project "$rel" "$dir"
}

prune_releases() {
  local base="$1" project="$2"
  local current=""
  current="$(current_rev "$base")"
  mapfile -t releases < <(find "$base/releases" -mindepth 1 -maxdepth 1 -type d -printf '%T@ %f\n' | sort -nr | awk '{print $2}')
  local kept=0 rel
  for rel in "${releases[@]}"; do
    kept=$((kept + 1))
    if (( kept > KEEP )) && [[ "$rel" != "$current" ]]; then
      down_legacy_project "$rel" "${base}/releases/${rel}"
      rm -rf -- "${base}/releases/${rel}"
    fi
  done
  "$DOCKER_BIN" image prune -f >/dev/null || true
}

up_release() {
  local project="$1" dir="$2" wait="$3" migrate="$4"
  compose "$project" "$dir" config >/dev/null || return 1
  compose "$project" "$dir" pull || return 1
  if compose "$project" "$dir" --profile migrate config --services 2>/dev/null | grep -qx "$migrate"; then
    compose "$project" "$dir" --profile migrate run --rm "$migrate" || return 1
  fi
  local seconds="${wait%s}"
  compose "$project" "$dir" up -d --wait --wait-timeout "$seconds" --remove-orphans || return 1
}

take_lock() {
  local app="$1" env="$2"
  mkdir -p "$LOCK_DIR"
  exec 9>"${LOCK_DIR}/${app}-${env}.lock"
  flock -n 9 || die "deploy already running for ${app}/${env}"
}

cmd_status() {
  local app="$1" env="$2"
  local base deployed
  base="$(app_dir "$app" "$env")"
  deployed="$base/deployed.json"
  [[ -f "$deployed" ]] || die "no deployed.json for ${app}/${env}"
  cat "$deployed"
}

cmd_rollback() {
  local app="$1" env="$2"
  local base prev current wait migrate project
  base="$(app_dir "$app" "$env")"
  take_lock "$app" "$env"
  [[ -L "$base/current" ]] || die "no current release to roll back from"
  current="$(current_rev "$base")"
  prev="$(previous_rev "$base")"
  [[ -n "$prev" && -d "$base/releases/$prev" ]] || die "no previous release"
  project="$(project_name "$app" "$env")"
  wait="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["wait_timeout"])' "$base/releases/$prev/manifest.json")"
  migrate="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("migrate_service") or "migrate")' "$base/releases/$prev/manifest.json")"
  up_release "$project" "$base/releases/$prev" "$wait" "$migrate"
  ln -sfn "releases/${prev}" "$base/current"
  ln -sfn "releases/${current}" "$base/previous"
  write_deployed "$base/releases/$prev" "$prev" "$current"
}

cmd_check() {
  local app="$1" env="$2"
  local base current project
  base="$(app_dir "$app" "$env")"
  current="$(current_rev "$base")"
  [[ -n "$current" && -d "$base/releases/$current" ]] || die "no current release to check"
  project="$(project_name "$app" "$env")"
  policy_check "$base/releases/$current" "$(allow_prefix "$app" "$env")"
  python3 - "$DOCKER_BIN" "$project" "$base/releases/$current" <<'PY'
import json, os, subprocess, sys
from pathlib import Path

docker, project, release = sys.argv[1], sys.argv[2], Path(sys.argv[3])
try:
    import yaml
except ImportError as exc:
    raise SystemExit("python3 yaml is required for check") from exc

docs = []
for name in ("compose.merged.yaml", "images.override.yaml"):
    docs.append(yaml.safe_load((release / name).read_text(encoding="utf-8")) or {})

merged = {}
for doc in docs:
    raw = doc.get("services") or {}
    if not isinstance(raw, dict):
        continue
    for name, svc in raw.items():
        if isinstance(svc, dict):
            merged.setdefault(name, {}).update(svc)

stateful_names = {"redis", "postgres", "db", "database"}

def is_stateful(name, svc):
    labels = svc.get("labels") or {}
    if isinstance(labels, list):
        labels = dict(item.split("=", 1) if "=" in item else (item, "true") for item in labels)
    if str(labels.get("papita.stateful", "")).lower() in {"1", "true", "yes"}:
        return True
    return name.lower() in stateful_names

cmd = [
    docker, "compose", "-p", project, "--project-directory", str(release),
    "-f", str(release / "compose.merged.yaml"),
    "-f", str(release / "images.override.yaml"),
    "ps", "-a", "--format", "json",
]
proc = subprocess.run(cmd, check=False, capture_output=True, text=True)
if proc.returncode != 0:
    print(proc.stderr or "compose ps failed", file=sys.stderr)
    raise SystemExit(1)

rows = []
text = (proc.stdout or "").strip()
if text:
    if text.startswith("["):
        rows = json.loads(text)
    else:
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]

by_service = {}
for row in rows:
    name = row.get("Service") or row.get("service") or ""
    if name:
        by_service[name] = row

def healthy(row):
    state = str(row.get("State") or row.get("state") or "").lower()
    health = str(row.get("Health") or row.get("health") or "").lower()
    if state not in {"running"}:
        return False
    if health in {"unhealthy"}:
        return False
    return True

drifted = []
stateful_drift = []
for name, svc in merged.items():
    if "migrate" in (svc.get("profiles") or []):
        continue
    row = by_service.get(name)
    if row is None or not healthy(row):
        drifted.append(name)
        if is_stateful(name, svc):
            stateful_drift.append(name)

if not drifted:
    raise SystemExit(0)

print("papita-compose-reconcile: drift " + ",".join(drifted), file=sys.stderr)
if stateful_drift:
    print(
        "papita-compose-reconcile: stateful drift not auto-corrected: "
        + ",".join(stateful_drift),
        file=sys.stderr,
    )
    raise SystemExit(2)

heal = [
    docker, "compose", "-p", project, "--project-directory", str(release),
    "-f", str(release / "compose.merged.yaml"),
    "-f", str(release / "images.override.yaml"),
    "up", "-d", "--wait", "--remove-orphans",
]
heal_proc = subprocess.run(heal, check=False)
if heal_proc.returncode != 0:
    raise SystemExit(2)
print("papita-compose-reconcile: restored " + ",".join(drifted), file=sys.stderr)
raise SystemExit(0)
PY
}

cmd_deploy() {
  local app="$1" env="$2" rev="$3"
  local base wait migrate manifest_rev prefix previous="" project
  local tmp=""
  need tar
  need python3
  need flock
  base="$(app_dir "$app" "$env")"
  mkdir -p "$base/releases"
  take_lock "$app" "$env"
  project="$(project_name "$app" "$env")"

  tmp="$(mktemp -d "${TMPDIR:-/tmp}/papita-reconcile.XXXXXX")"
  # Globals so the EXIT trap still sees them after cmd_deploy returns.
  RECONCILE_TRAP_TMP="$tmp"
  RECONCILE_TRAP_BASE="$base"
  RECONCILE_TRAP_PROJECT="$project"
  RECONCILE_TRAP_REV="$rev"
  RECONCILE_TRAP_PREVIOUS=""
  RECONCILE_TRAP_WAIT=""
  RECONCILE_TRAP_MIGRATE=""
  RECONCILE_TRAP_STARTED=0
  RECONCILE_TRAP_COMMITTED=0
  restore_previous() {
    down_project "$RECONCILE_TRAP_PROJECT" "$RECONCILE_TRAP_BASE/releases/$RECONCILE_TRAP_REV"
    down_legacy_project "$RECONCILE_TRAP_REV" "$RECONCILE_TRAP_BASE/releases/$RECONCILE_TRAP_REV"
    if [[ -n "$RECONCILE_TRAP_PREVIOUS" && -d "$RECONCILE_TRAP_BASE/releases/$RECONCILE_TRAP_PREVIOUS" ]]; then
      echo "papita-compose-reconcile: deploy failed; rolling back to ${RECONCILE_TRAP_PREVIOUS}" >&2
      up_release "$RECONCILE_TRAP_PROJECT" "$RECONCILE_TRAP_BASE/releases/$RECONCILE_TRAP_PREVIOUS" \
        "$RECONCILE_TRAP_WAIT" "$RECONCILE_TRAP_MIGRATE" || true
    fi
    if [[ "$RECONCILE_TRAP_REV" != "$RECONCILE_TRAP_PREVIOUS" ]]; then
      rm -rf -- "$RECONCILE_TRAP_BASE/releases/$RECONCILE_TRAP_REV"
    fi
  }
  on_exit() {
    rm -rf -- "${RECONCILE_TRAP_TMP:-}"
    if [[ "${RECONCILE_TRAP_STARTED:-0}" -eq 1 && "${RECONCILE_TRAP_COMMITTED:-0}" -eq 0 ]]; then
      restore_previous
    fi
  }
  trap on_exit EXIT
  tar -xf - -C "$tmp"
  [[ -f "$tmp/manifest.json" ]] || die "bundle is missing manifest.json"
  if ! verify_manifest "$tmp" >"$tmp/.meta"; then
    die "bundle checksum verification failed"
  fi
  mapfile -t meta <"$tmp/.meta"
  wait="${meta[0]}"
  migrate="${meta[1]}"
  manifest_rev="${meta[2]}"
  [[ -z "$manifest_rev" || "$manifest_rev" == "$rev" ]] || die "revision mismatch"
  prefix="$(allow_prefix "$app" "$env")"
  policy_check "$tmp" "$prefix"

  previous="$(current_rev "$base")"
  RECONCILE_TRAP_PREVIOUS="$previous"
  RECONCILE_TRAP_WAIT="$wait"
  RECONCILE_TRAP_MIGRATE="$migrate"

  rm -rf -- "$base/releases/$rev"
  mkdir -p "$base/releases/$rev"
  cp -a "$tmp"/. "$base/releases/$rev/"
  RECONCILE_TRAP_STARTED=1

  if ! up_release "$project" "$base/releases/$rev" "$wait" "$migrate"; then
    restore_previous
    RECONCILE_TRAP_STARTED=0
    die "deploy failed"
  fi

  if [[ -n "$previous" && "$previous" != "$rev" ]]; then
    ln -sfn "releases/${previous}" "$base/previous"
  fi
  ln -sfn "releases/${rev}" "$base/current"
  write_deployed "$base/releases/$rev" "$rev" "$previous"
  prune_releases "$base" "$project"
  RECONCILE_TRAP_COMMITTED=1
  RECONCILE_TRAP_STARTED=0
  # Stop leftover Compose projects that used the revision as the project name.
  if [[ -n "$previous" && "$previous" != "$rev" ]]; then
    down_legacy_project "$previous" "$base/releases/$previous"
  fi
}

main() {
  local cmd="${1:-}"
  case "$cmd" in
    deploy)
      [[ $# -eq 4 ]] || die "usage: deploy <app> <env> <revision>"
      if ! valid_label "$2" || ! valid_label "$3" || ! valid_rev "$4"; then
        die "invalid app, env or revision"
      fi
      allowlisted "$2" "$3" || die "app/env is not allowlisted"
      cmd_deploy "$2" "$3" "$4"
      ;;
    status)
      [[ $# -eq 3 ]] || die "usage: status <app> <env>"
      if ! valid_label "$2" || ! valid_label "$3"; then
        die "invalid app or env"
      fi
      allowlisted "$2" "$3" || die "app/env is not allowlisted"
      cmd_status "$2" "$3"
      ;;
    rollback)
      [[ $# -eq 3 ]] || die "usage: rollback <app> <env>"
      if ! valid_label "$2" || ! valid_label "$3"; then
        die "invalid app or env"
      fi
      allowlisted "$2" "$3" || die "app/env is not allowlisted"
      cmd_rollback "$2" "$3"
      ;;
    check)
      [[ $# -eq 3 ]] || die "usage: check <app> <env>"
      if ! valid_label "$2" || ! valid_label "$3"; then
        die "invalid app or env"
      fi
      allowlisted "$2" "$3" || die "app/env is not allowlisted"
      cmd_check "$2" "$3"
      ;;
    *)
      die "accepted commands: deploy, status, rollback, check"
      ;;
  esac
}

main "$@"
