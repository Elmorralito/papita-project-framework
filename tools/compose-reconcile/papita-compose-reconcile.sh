#!/usr/bin/env bash
# Guest-side Compose reconcile. Hub installs a pinned copy; ForceCommand only accepts
# deploy, status and rollback. Bundle tar arrives on stdin for deploy.
set -euo pipefail

readonly ROOT="${PAPITA_COMPOSE_ROOT:-/srv/papita}"
readonly ALLOW_DIR="${PAPITA_ALLOWLIST_DIR:-/etc/papita/compose-apps.d}"
readonly KEEP="${PAPITA_KEEP_RELEASES:-5}"
readonly DOCKER_BIN="${DOCKER:-docker}"
readonly LOCK_DIR="${PAPITA_LOCK_DIR:-/run/papita}"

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
  local dir="$1"
  shift
  "$DOCKER_BIN" compose \
    --project-directory "$dir" \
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
    if digest != expected:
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
  local dir="$1" rev="$2"
  python3 - "$dir" "$rev" <<'PY'
import json, sys
from datetime import datetime, timezone
from pathlib import Path

release = Path(sys.argv[1])
rev = sys.argv[2]
manifest = json.loads((release / "manifest.json").read_text(encoding="utf-8"))
payload = {
    "revision": rev,
    "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "files": manifest.get("files") or {},
}
(release.parent.parent / "deployed.json").write_text(
    json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
)
PY
}

prune_releases() {
  local base="$1"
  local current=""
  if [[ -L "$base/current" ]]; then
    current="$(basename "$(readlink "$base/current")")"
  fi
  mapfile -t releases < <(find "$base/releases" -mindepth 1 -maxdepth 1 -type d -printf '%T@ %f\n' | sort -nr | awk '{print $2}')
  local kept=0 rel
  for rel in "${releases[@]}"; do
    kept=$((kept + 1))
    if (( kept > KEEP )) && [[ "$rel" != "$current" ]]; then
      rm -rf -- "${base}/releases/${rel}"
    fi
  done
  "$DOCKER_BIN" image prune -f >/dev/null || true
}

up_release() {
  local dir="$1" wait="$2" migrate="$3"
  compose "$dir" config >/dev/null || return 1
  compose "$dir" pull || return 1
  if compose "$dir" --profile migrate config --services 2>/dev/null | grep -qx "$migrate"; then
    compose "$dir" --profile migrate run --rm "$migrate" || return 1
  fi
  local seconds="${wait%s}"
  compose "$dir" up -d --wait --wait-timeout "$seconds" --remove-orphans || return 1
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
  local base prev wait migrate
  base="$(app_dir "$app" "$env")"
  [[ -L "$base/current" ]] || die "no current release to roll back from"
  prev="$(find "$base/releases" -mindepth 1 -maxdepth 1 -type d -printf '%T@ %f\n' | sort -nr | awk 'NR==2 {print $2}')"
  [[ -n "$prev" ]] || die "no previous release"
  wait="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["wait_timeout"])' "$base/releases/$prev/manifest.json")"
  migrate="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("migrate_service") or "migrate")' "$base/releases/$prev/manifest.json")"
  up_release "$base/releases/$prev" "$wait" "$migrate"
  ln -sfn "releases/${prev}" "$base/current"
  write_deployed "$base/releases/$prev" "$prev"
}

cmd_deploy() {
  local app="$1" env="$2" rev="$3"
  local base wait migrate manifest_rev prefix previous=""
  local tmp=""
  need tar
  need python3
  need flock
  base="$(app_dir "$app" "$env")"
  mkdir -p "$LOCK_DIR" "$base/releases"
  exec 9>"${LOCK_DIR}/${app}-${env}.lock"
  flock -n 9 || die "deploy already running for ${app}/${env}"

  tmp="$(mktemp -d "${TMPDIR:-/tmp}/papita-reconcile.XXXXXX")"
  # Expand tmp now: locals are gone by the time the EXIT trap runs.
  # SC2064: expand tmp now because the local is gone when EXIT runs.
  # shellcheck disable=SC2064
  trap "rm -rf -- '$tmp'" EXIT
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

  if [[ -L "$base/current" ]]; then
    previous="$(basename "$(readlink "$base/current")")"
  fi

  rm -rf -- "$base/releases/$rev"
  mkdir -p "$base/releases/$rev"
  cp -a "$tmp"/. "$base/releases/$rev/"

  if ! up_release "$base/releases/$rev" "$wait" "$migrate"; then
    if [[ -n "$previous" && -d "$base/releases/$previous" ]]; then
      echo "papita-compose-reconcile: deploy failed; rolling back to ${previous}" >&2
      up_release "$base/releases/$previous" "$wait" "$migrate" || true
    fi
    die "deploy failed"
  fi

  ln -sfn "releases/${rev}" "$base/current"
  write_deployed "$base/releases/$rev" "$rev"
  prune_releases "$base"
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
    *)
      die "accepted commands: deploy, status, rollback"
      ;;
  esac
}

main "$@"
