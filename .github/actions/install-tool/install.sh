#!/usr/bin/env bash
# Install pinned, sha256-verified CI tools listed in tools.lock into "$RUNNER_TEMP/papita-bin" and
# add that directory to GITHUB_PATH.
#
# Usage: install.sh TOOL...     on a GitHub-hosted Linux runner (X64 or ARM64)
#        install.sh --check     validate tools.lock only; runs anywhere with bash 3.2+
set -euo pipefail

LOCK="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/tools.lock"
KNOWN_TOOLS="gitleaks actionlint zizmor kubeconform helm trivy argocd"
ARCHES="X64 ARM64"

RE_TOOL='^[a-z0-9-]+$'
RE_VERSION='^[0-9]+\.[0-9]+\.[0-9]+$'
RE_URL='^https://[A-Za-z0-9.-]+/[A-Za-z0-9._~/%+-]+$'
RE_FILE='^[A-Za-z0-9._+-]+$'
RE_SHA='^[0-9a-f]{64}$'
RE_MEMBER='^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*$'

L_TOOL=()
L_VERSION=()
L_ARCH=()
L_URL=()
L_SHA=()
L_KIND=()
L_MEMBER=()

die() {
  printf '::error::install-tool: %s\n' "$*" >&2
  exit 1
}

is_known() {
  case " $KNOWN_TOOLS " in
    *" $1 "*) return 0 ;;
  esac
  return 1
}

# check_row <line-number> <tool> <version> <arch> <url> <sha256> <kind> <member>
check_row() {
  local n="$1" tool="$2" version="$3" arch="$4" url="$5" sha="$6" kind="$7" member="$8"
  is_known "$tool" || die "tools.lock:$n: unknown tool '$tool'"
  [[ "$version" =~ $RE_VERSION ]] || die "tools.lock:$n: version '$version' is not X.Y.Z"
  case "$arch" in
    X64 | ARM64) ;;
    *) die "tools.lock:$n: arch '$arch' is not X64 or ARM64" ;;
  esac
  [[ "$url" =~ $RE_URL ]] || die "tools.lock:$n: url is not a plain https URL"
  [[ "${url##*/}" =~ $RE_FILE ]] || die "tools.lock:$n: url does not end in a file name"
  case "$url" in
    *"$version"*) ;;
    *) die "tools.lock:$n: url does not contain version $version" ;;
  esac
  [[ "$sha" =~ $RE_SHA ]] || die "tools.lock:$n: sha256 is not 64 lowercase hex characters"
  case "$kind" in
    tar.gz)
      [[ "$member" =~ $RE_MEMBER ]] || die "tools.lock:$n: tar.gz needs a relative member path"
      case "/$member/" in
        */../* | */./*) die "tools.lock:$n: member must not contain . or .. segments" ;;
      esac
      ;;
    bin | wheel)
      [ -z "$member" ] || die "tools.lock:$n: member must be empty for kind $kind"
      ;;
    *) die "tools.lock:$n: kind '$kind' is not tar.gz, bin or wheel" ;;
  esac
  if [ "$tool" = zizmor ] && [ "$kind" != wheel ]; then die "tools.lock:$n: zizmor must be a wheel"; fi
  if [ "$tool" != zizmor ] && [ "$kind" = wheel ]; then die "tools.lock:$n: only zizmor installs from a wheel"; fi
}

# find_row <tool> <arch>: prints the index of the matching row, or nothing.
find_row() {
  local i
  for ((i = 0; i < ${#L_TOOL[@]}; i++)); do
    if [ "${L_TOOL[$i]}" = "$1" ] && [ "${L_ARCH[$i]}" = "$2" ]; then
      printf '%s\n' "$i"
      return 0
    fi
  done
}

load_lock() {
  [ -f "$LOCK" ] || die "missing $LOCK"
  local n=0 line
  local -a f
  while IFS= read -r line || [ -n "$line" ]; do
    n=$((n + 1))
    case "$line" in
      '' | '#'*) continue ;;
    esac
    IFS=$'\t' read -r -a f <<<"$line"
    if [ "${#f[@]}" -lt 6 ] || [ "${#f[@]}" -gt 7 ]; then
      die "tools.lock:$n: expected 6 or 7 tab-separated columns, got ${#f[@]}"
    fi
    check_row "$n" "${f[0]}" "${f[1]}" "${f[2]}" "${f[3]}" "${f[4]}" "${f[5]}" "${f[6]:-}"
    if [ -n "$(find_row "${f[0]}" "${f[2]}")" ]; then die "tools.lock:$n: duplicate ${f[0]} ${f[2]}"; fi
    L_TOOL+=("${f[0]}")
    L_VERSION+=("${f[1]}")
    L_ARCH+=("${f[2]}")
    L_URL+=("${f[3]}")
    L_SHA+=("${f[4]}")
    L_KIND+=("${f[5]}")
    L_MEMBER+=("${f[6]:-}")
  done <"$LOCK"
}

check_lock() {
  local tool arch idx version
  for tool in $KNOWN_TOOLS; do
    version=""
    for arch in $ARCHES; do
      idx="$(find_row "$tool" "$arch")"
      [ -n "$idx" ] || die "tools.lock: no $tool row for $arch"
      if [ -n "$version" ] && [ "${L_VERSION[$idx]}" != "$version" ]; then
        die "tools.lock: $tool versions differ across architectures"
      fi
      version="${L_VERSION[$idx]}"
    done
    printf '%s %s\n' "$tool" "$version"
  done
  printf 'tools.lock: %d rows OK\n' "${#L_TOOL[@]}"
}

install_one() {
  local tool="$1" idx url sha kind member version file dest req venv
  idx="$(find_row "$tool" "$RUNNER_ARCH")"
  [ -n "$idx" ] || die "no $tool build for $RUNNER_ARCH in tools.lock"
  version="${L_VERSION[$idx]}"
  url="${L_URL[$idx]}"
  sha="${L_SHA[$idx]}"
  kind="${L_KIND[$idx]}"
  member="${L_MEMBER[$idx]}"
  file="${url##*/}"
  dest="$WORK/$file"

  curl --proto '=https' --proto-redir '=https' --tlsv1.2 -fsSL --retry 3 -o "$dest" "$url"
  (cd "$WORK" && printf '%s  %s\n' "$sha" "$file" | sha256sum --strict --quiet -c -) ||
    die "sha256 mismatch for $file"

  case "$kind" in
    tar.gz)
      mkdir "$WORK/$tool"
      tar -xzf "$dest" -C "$WORK/$tool" --no-same-owner -- "$member"
      install -m 0755 "$WORK/$tool/$member" "$BIN_DIR/$tool"
      ;;
    bin)
      install -m 0755 "$dest" "$BIN_DIR/$tool"
      ;;
    wheel)
      venv="$RUNNER_TEMP/papita-$tool-venv"
      req="$WORK/$tool-requirements.txt"
      printf '%s @ file://%s --hash=sha256:%s\n' "$tool" "$dest" "$sha" >"$req"
      python3 -m venv "$venv"
      "$venv/bin/pip" install --quiet --disable-pip-version-check --no-deps --no-index \
        --only-binary=:all: --require-hashes -r "$req"
      ln -sf "$venv/bin/$tool" "$BIN_DIR/$tool"
      ;;
  esac
  printf '%s %s\n' "$tool" "$version"
}

install_tools() {
  [ "${RUNNER_OS:-}" = Linux ] || die "only Linux runners are supported"
  case "${RUNNER_ARCH:-}" in
    X64 | ARM64) ;;
    *) die "unsupported runner architecture (need X64 or ARM64)" ;;
  esac
  [ -n "${RUNNER_TEMP:-}" ] && [ -d "$RUNNER_TEMP" ] || die "RUNNER_TEMP is not a directory"
  [ -n "${GITHUB_PATH:-}" ] || die "GITHUB_PATH is not set"
  [ "$#" -gt 0 ] || die "no tools requested"

  local tool seen=" "
  for tool in "$@"; do
    [[ "$tool" =~ $RE_TOOL ]] || die "invalid tool name (known: $KNOWN_TOOLS)"
    is_known "$tool" || die "unknown tool '$tool' (known: $KNOWN_TOOLS)"
    case "$seen" in
      *" $tool "*) die "duplicate tool '$tool'" ;;
    esac
    seen="$seen$tool "
  done

  BIN_DIR="$RUNNER_TEMP/papita-bin"
  mkdir -p "$BIN_DIR"
  WORK="$(mktemp -d "$RUNNER_TEMP/papita-install.XXXXXX")"
  for tool in "$@"; do
    install_one "$tool"
  done
  if ! grep -qxF "$BIN_DIR" "$GITHUB_PATH" 2>/dev/null; then
    printf '%s\n' "$BIN_DIR" >>"$GITHUB_PATH"
  fi
}

load_lock
if [ "${1:-}" = "--check" ]; then
  [ "$#" -eq 1 ] || die "--check takes no other arguments"
  check_lock
  exit 0
fi
check_lock >/dev/null
install_tools "$@"
