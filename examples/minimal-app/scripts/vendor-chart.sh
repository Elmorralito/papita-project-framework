#!/usr/bin/env bash
# Vendor the papita-app-lib library chart of framework v0.1.0 into
# deploy/chart/vendor/ and refresh Chart.lock. Commit both; deploy/chart/charts/ stays ignored.
# `copier update` rewrites the version and commit below when you move to a new release.
set -euo pipefail

readonly VERSION="0.1.0"
readonly EXPECTED_COMMIT="0000000000000000000000000000000000000000"
readonly REPOSITORY="https://github.com/Elmorralito/papita-project-framework.git"

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
chart_dir="${repo_root}/deploy/chart"
vendor_dir="${chart_dir}/vendor"

for tool in git helm; do
  command -v "${tool}" > /dev/null || { echo "${tool} is required" >&2; exit 1; }
done

work_dir=$(mktemp -d)
trap 'rm -rf -- "${work_dir}"' EXIT

git -c advice.detachedHead=false clone --quiet --depth 1 --filter=blob:none --sparse \
  --branch "v${VERSION}" "${REPOSITORY}" "${work_dir}/framework"
git -C "${work_dir}/framework" sparse-checkout set charts/papita-app-lib

commit=$(git -C "${work_dir}/framework" rev-parse HEAD)
if [[ "${EXPECTED_COMMIT}" =~ ^0+$ ]]; then
  echo "framework_commit is unset: v${VERSION} resolved to ${commit}; record it with copier update" >&2
elif [[ "${commit}" != "${EXPECTED_COMMIT}" ]]; then
  echo "v${VERSION} resolved to ${commit}, expected ${EXPECTED_COMMIT}; refusing a moved tag" >&2
  exit 1
fi

source_chart="${work_dir}/framework/charts/papita-app-lib"
grep -qx "version: ${VERSION}" "${source_chart}/Chart.yaml" \
  || { echo "papita-app-lib in v${VERSION} does not declare version ${VERSION}" >&2; exit 1; }

mkdir -p "${vendor_dir}"
if [[ -d "${vendor_dir}/papita-app-lib" ]]; then
  rm -rf -- "${vendor_dir}/papita-app-lib"
fi
cp -R "${source_chart}" "${vendor_dir}/papita-app-lib"
rm -rf -- "${vendor_dir}/papita-app-lib/tests"

helm dependency update "${chart_dir}"
echo "vendored papita-app-lib ${VERSION} (${commit})"
