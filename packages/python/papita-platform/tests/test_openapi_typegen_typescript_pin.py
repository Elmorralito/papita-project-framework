"""Framework-repo guard: @papita/openapi-typegen must stay on TypeScript 5 for openapi-typescript."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[4]
_TYPEGEN_MANIFEST = _REPO_ROOT / "packages/ts/openapi-typegen/package.json"
_LOCKFILE = _REPO_ROOT / "pnpm-lock.yaml"
_OPENAPI_TS_RESOLUTION = re.compile(
    r"openapi-typescript@7\.\d+\.\d+\(typescript@(?P<version>[^)]+)\)"
)


@pytest.mark.skipif(not (_REPO_ROOT / "package.json").is_file(), reason="not the framework monorepo checkout")
def test_root_pnpm_override_pins_openapi_typescript_compiler() -> None:
    root = json.loads((_REPO_ROOT / "package.json").read_text(encoding="utf-8"))
    version = root.get("pnpm", {}).get("overrides", {}).get("openapi-typescript>typescript")
    assert isinstance(version, str) and version.startswith("5."), (
        "root package.json must pnpm-override openapi-typescript>typescript to TypeScript 5 "
        f"(got {version!r})"
    )


@pytest.mark.skipif(not _TYPEGEN_MANIFEST.is_file(), reason="not the framework monorepo checkout")
def test_openapi_typegen_package_pins_typescript_five() -> None:
    data = json.loads(_TYPEGEN_MANIFEST.read_text(encoding="utf-8"))
    version = data["dependencies"]["typescript"]
    assert version.startswith("5."), (
        "openapi-typescript needs the TypeScript 5 compiler API; "
        f"keep packages/ts/openapi-typegen on TypeScript 5 (got {version!r}). "
        "See docs/architecture/frontend.md and packages/ts/openapi-typegen/README.md."
    )


@pytest.mark.skipif(not _LOCKFILE.is_file(), reason="not the framework monorepo checkout")
def test_lockfile_isolates_openapi_typescript_on_typescript_five() -> None:
    text = _LOCKFILE.read_text(encoding="utf-8")
    match = _OPENAPI_TS_RESOLUTION.search(text)
    assert match is not None, "pnpm-lock.yaml must record openapi-typescript resolved against TypeScript 5"
    assert match.group("version").startswith("5."), (
        "openapi-typescript must not resolve against TypeScript 7 "
        f"(lockfile has typescript@{match.group('version')})"
    )