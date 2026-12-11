"""``papita versions``: keep every package manifest in a repo on one SemVer line.

Discovers ``pyproject.toml``, ``package.json`` and Helm ``Chart.yaml`` files, reports their
versions, checks that they agree, and rewrites them in place for a release. Edits are
line-level so formatting and comments survive. Stdlib only.
"""

from __future__ import annotations

import fnmatch
import json
import re
import subprocess
import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

MANIFEST_NAMES = ("pyproject.toml", "package.json", "Chart.yaml")
DEFAULT_EXCLUDES = (
    "examples/*",
    "template/*",
    "tests/*",
    "*/tests/*",
    "*/fixtures/*",
    "*node_modules/*",
    "*.venv/*",
)
_SEMVER = re.compile(
    r"^(?P<release>(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*))"
    r"(?:-(?P<pre>[0-9A-Za-z.-]+))?(?:\+(?P<build>[0-9A-Za-z.-]+))?$"
)
_PEP440_PRE = {"alpha": "a", "a": "a", "beta": "b", "b": "b", "rc": "rc"}
_TOML_TABLE = re.compile(r"^\s*\[([^\[\]]+)\]\s*(?:#.*)?$")
_TOML_VERSION = re.compile(r'^(\s*version\s*=\s*)(["\'])([^"\']*)\2')
_JSON_VERSION = re.compile(r'^([ \t]*)"version"(\s*:\s*)"([^"]*)"', re.MULTILINE)
_CHART_FIELD = re.compile(r"^(version|appVersion):(\s*)([\"']?)([^\"'\s#]*)\3", re.MULTILINE)


class VersionError(ValueError):
    """Raised for an invalid version or a manifest that cannot be updated safely."""


@dataclass(frozen=True, slots=True)
class Manifest:
    """One version-carrying file."""

    path: Path
    kind: str  # "python" | "node" | "helm"
    version: str

    def display(self, root: Path) -> str:
        """Tab-separated ``path kind version`` line."""
        return f"{self.path.relative_to(root).as_posix()}\t{self.kind}\t{self.version}"


def parse_semver(value: str) -> str:
    """Return ``value`` without a leading ``v`` if it is valid SemVer 2.0."""
    version = value.strip().removeprefix("v")
    if not _SEMVER.fullmatch(version):
        raise VersionError(f"not a SemVer version: {value!r}")
    return version


def to_pep440(version: str) -> str:
    """Convert SemVer to the normalized PEP 440 form (``1.2.0-rc.1`` → ``1.2.0rc1``)."""
    match = _SEMVER.fullmatch(version)
    if not match:
        raise VersionError(f"not a SemVer version: {version!r}")
    result = match["release"]
    if match["pre"]:
        token, _, number = match["pre"].partition(".")
        if token.lower() not in _PEP440_PRE or not (number or "0").isdigit():
            raise VersionError(
                f"pre-release {match['pre']!r} has no PEP 440 equivalent; use alpha, beta or rc"
            )
        result += f"{_PEP440_PRE[token.lower()]}{int(number or 0)}"
    if match["build"]:
        result += "+" + match["build"].replace("-", ".")
    return result


def comparable(version: str) -> str:
    """Form used to compare versions across ecosystems (SemVer is mapped to PEP 440)."""
    version = version.strip().removeprefix("v")
    return to_pep440(version) if _SEMVER.fullmatch(version) else version


def _candidate_files(root: Path) -> list[Path]:
    try:
        out = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", "ls-files", "-z", "--", *(f"*{name}" for name in MANIFEST_NAMES)],  # noqa: S607
            cwd=root,
            check=True,
            capture_output=True,
        ).stdout
        return [root / rel for rel in out.decode().split("\0") if rel and Path(rel).name in MANIFEST_NAMES]
    except (OSError, subprocess.CalledProcessError):
        return sorted(p for name in MANIFEST_NAMES for p in root.rglob(name))


def _excluded(rel: str, excludes: Iterable[str]) -> bool:
    return any(fnmatch.fnmatchcase(rel, pattern) for pattern in excludes)


def _pyproject_version(path: Path) -> str | None:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    project = data.get("project", {})
    if "version" in project:
        return str(project["version"])
    if "version" in project.get("dynamic", []):
        return None
    poetry = data.get("tool", {}).get("poetry", {})
    return str(poetry["version"]) if "version" in poetry else None


def _package_json_version(path: Path) -> str | None:
    data = json.loads(path.read_text(encoding="utf-8"))
    version = data.get("version") if isinstance(data, dict) else None
    return str(version) if version is not None else None


def _chart_version(path: Path) -> str | None:
    for match in _CHART_FIELD.finditer(path.read_text(encoding="utf-8")):
        if match[1] == "version":
            return match[4]
    return None


_READERS = {
    "pyproject.toml": ("python", _pyproject_version),
    "package.json": ("node", _package_json_version),
    "Chart.yaml": ("helm", _chart_version),
}


def discover(root: Path, excludes: Sequence[str] = DEFAULT_EXCLUDES) -> list[Manifest]:
    """Return every manifest under ``root`` that declares a static version."""
    manifests = []
    for path in sorted(set(_candidate_files(root))):
        rel = path.relative_to(root).as_posix()
        if _excluded(rel, excludes) or not path.is_file():
            continue
        kind, reader = _READERS[path.name]
        version = reader(path)
        if version is not None:
            manifests.append(Manifest(path, kind, version))
    return manifests


def common_version(manifests: Sequence[Manifest]) -> str:
    """Return the shared version, or raise listing the manifests that disagree."""
    if not manifests:
        raise VersionError("no versioned manifests found")
    reference = manifests[0]
    target = comparable(reference.version)
    mismatched = [m for m in manifests if comparable(m.version) != target]
    if mismatched:
        listing = ", ".join(f"{m.path.name}={m.version}" for m in (reference, *mismatched))
        raise VersionError(f"manifests disagree: {listing}")
    return reference.version


def _set_pyproject(text: str, version: str) -> str:
    data = tomllib.loads(text)
    table = "project" if "version" in data.get("project", {}) else "tool.poetry"
    lines = text.splitlines(keepends=True)
    current = ""
    for index, line in enumerate(lines):
        header = _TOML_TABLE.match(line)
        if header:
            current = header[1].strip()
            continue
        match = _TOML_VERSION.match(line) if current == table else None
        if match:
            lines[index] = f"{match[1]}{match[2]}{to_pep440(version)}{match[2]}{line[match.end() :]}"
            return "".join(lines)
    raise VersionError(f"no static version in [{table}]")


def _set_package_json(text: str, version: str) -> str:
    matches = list(_JSON_VERSION.finditer(text))
    if not matches:
        raise VersionError("no version field")
    top = min(matches, key=lambda m: len(m[1]))
    updated = f'{text[: top.start()]}{top[1]}"version"{top[2]}"{version}"{text[top.end() :]}'
    if json.loads(updated).get("version") != version:
        raise VersionError("could not locate the top-level version field")
    return updated


def _set_chart(text: str, version: str) -> str:
    def replace(match: re.Match[str]) -> str:
        return f"{match[1]}:{match[2]}{match[3]}{version}{match[3]}"

    updated, count = _CHART_FIELD.subn(replace, text)
    if count == 0:
        raise VersionError("no version field")
    return updated


_WRITERS = {"python": _set_pyproject, "node": _set_package_json, "helm": _set_chart}


def set_version(manifests: Sequence[Manifest], version: str) -> list[Path]:
    """Rewrite every manifest to ``version``; returns the files that changed."""
    version = parse_semver(version)
    pending = []
    for manifest in manifests:
        text = manifest.path.read_text(encoding="utf-8")
        try:
            updated = _WRITERS[manifest.kind](text, version)
        except VersionError as exc:
            raise VersionError(f"{manifest.path}: {exc}") from exc
        if updated != text:
            pending.append((manifest.path, updated))
    for path, updated in pending:
        path.write_text(updated, encoding="utf-8")
    return [path for path, _ in pending]


def stage(root: Path, paths: Sequence[Path]) -> None:
    """``git add`` the given files (used by release tooling that commits afterwards)."""
    if paths:
        subprocess.run(  # noqa: S603 - fixed argv, paths come from discovery
            ["git", "add", "--", *(str(p.relative_to(root)) for p in paths)],  # noqa: S607
            cwd=root,
            check=True,
        )
