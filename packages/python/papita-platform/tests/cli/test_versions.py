from __future__ import annotations

import json
import subprocess
import tomllib
from pathlib import Path

import pytest

from papita.cli.main import main
from papita.cli.versions import (
    VersionError,
    common_version,
    comparable,
    discover,
    parse_semver,
    set_version,
    stale_internal_ranges,
    to_pep440,
)

PYPROJECT = """[project]
name = "demo"
version = "0.1.0"  # managed by papita versions

[tool.other]
version = "9.9.9"
"""
POETRY = '[tool.poetry]\nname = "legacy"\nversion = "0.1.0"\n'
PACKAGE_JSON = """{
  "name": "@demo/web",
  "version": "0.1.0",
  "dependencies": {
    "inner": "1.0.0"
  },
  "nested": {
    "version": "7.7.7"
  }
}
"""
CHART = """apiVersion: v2
name: demo-lib
type: library
version: 0.1.0
appVersion: "0.1.0"
dependencies:
  - name: common
    version: 2.0.0
"""


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _write(tmp_path, "packages/python/demo/pyproject.toml", PYPROJECT)
    _write(tmp_path, "packages/python/legacy/pyproject.toml", POETRY)
    _write(tmp_path, "packages/ts/web/package.json", PACKAGE_JSON)
    _write(tmp_path, "charts/demo-lib/Chart.yaml", CHART)
    _write(tmp_path, "package.json", '{\n  "private": true\n}\n')
    _write(tmp_path, "tools/pyproject.toml", '[project]\nname = "dyn"\ndynamic = ["version"]\n')
    _write(tmp_path, "examples/app/package.json", '{"version": "3.0.0"}\n')
    _write(tmp_path, "deploy/chart/vendor/papita-app-lib/Chart.yaml", "name: lib\nversion: 9.9.9\n")
    _write(tmp_path, "packages/ts/web/node_modules/dep/package.json", '{"version": "5.0.0"}\n')
    return tmp_path


def test_discover_skips_unversioned_and_excluded(repo: Path) -> None:
    found = {m.path.relative_to(repo).as_posix(): (m.kind, m.version) for m in discover(repo)}
    assert found == {
        "charts/demo-lib/Chart.yaml": ("helm", "0.1.0"),
        "packages/python/demo/pyproject.toml": ("python", "0.1.0"),
        "packages/python/legacy/pyproject.toml": ("python", "0.1.0"),
        "packages/ts/web/package.json": ("node", "0.1.0"),
    }
    assert common_version(discover(repo)) == "0.1.0"


COPIER = """_subdirectory: template

framework_version:
  type: str
  help: Framework release to depend on (SemVer, without the leading v)
  default: "0.1.0"
  validator: >-
    {% if not (framework_version | regex_search('^\\d+\\.\\d+\\.\\d+$')) %}
    Use a SemVer version such as 1.2.3.
    {% endif %}

framework_commit:
  type: str
  default: "0000000000000000000000000000000000000000"
"""


def test_copier_framework_version_is_a_manifest_and_only_its_default_moves(repo: Path) -> None:
    copier = _write(repo, "copier.yml", COPIER)
    assert ("copier", "0.1.0") in {(m.kind, m.version) for m in discover(repo)}
    assert common_version(discover(repo)) == "0.1.0"
    set_version(discover(repo), "1.2.0")
    assert copier.read_text(encoding="utf-8") == COPIER.replace('default: "0.1.0"', 'default: "1.2.0"')
    assert common_version(discover(repo)) == "1.2.0"


def test_copier_without_framework_version_is_not_a_manifest(repo: Path) -> None:
    _write(repo, "copier.yml", "_subdirectory: template\nproject_name:\n  type: str\n  default: demo\n")
    assert all(m.kind != "copier" for m in discover(repo))


def test_copier_version_mismatch_is_reported(repo: Path) -> None:
    _write(repo, "copier.yml", COPIER.replace('default: "0.1.0"', 'default: "0.0.9"'))
    with pytest.raises(VersionError, match="manifests disagree"):
        common_version(discover(repo))


def test_discover_skips_the_framework_checkout(repo: Path) -> None:
    framework = ".papita-framework/packages/python/papita-platform/pyproject.toml"
    _write(repo, framework, '[project]\nname = "papita-platform"\nversion = "9.9.9"\n')
    _write(repo, ".papita-framework/charts/papita-app-lib/Chart.yaml", "name: lib\nversion: 9.9.9\n")
    assert all(".papita-framework" not in m.path.as_posix() for m in discover(repo))
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    assert framework in _git(repo, "ls-files")
    assert common_version(discover(repo)) == "0.1.0"


def test_set_version_updates_only_owned_fields(repo: Path) -> None:
    changed = set_version(discover(repo), "v1.2.0-rc.1")
    assert len(changed) == 4
    py = tomllib.loads((repo / "packages/python/demo/pyproject.toml").read_text())
    assert py["project"]["version"] == "1.2.0rc1"
    assert py["tool"]["other"]["version"] == "9.9.9"
    assert "# managed by papita versions" in (repo / "packages/python/demo/pyproject.toml").read_text()
    assert (
        tomllib.loads((repo / "packages/python/legacy/pyproject.toml").read_text())["tool"]["poetry"][
            "version"
        ]
        == "1.2.0rc1"
    )
    pkg_text = (repo / "packages/ts/web/package.json").read_text()
    pkg = json.loads(pkg_text)
    assert (pkg["version"], pkg["nested"]["version"]) == ("1.2.0-rc.1", "7.7.7")
    assert pkg_text == PACKAGE_JSON.replace('"version": "0.1.0"', '"version": "1.2.0-rc.1"')
    chart = (repo / "charts/demo-lib/Chart.yaml").read_text()
    assert 'version: 1.2.0-rc.1\nappVersion: "1.2.0-rc.1"' in chart
    assert "    version: 2.0.0" in chart
    assert common_version(discover(repo)) in {"1.2.0rc1", "1.2.0-rc.1"}
    assert set_version(discover(repo), "1.2.0-rc.1") == []


SIBLING_JSON = """{
  "name": "@demo/ui",
  "version": "0.1.0",
  "peerDependencies": {
    "@demo/web": "^0.1.0",
    "react": "^19.0.0"
  },
  "devDependencies": {
    "@demo/web": "0.1.0",
    "@demo/other": "~0.1.0"
  },
  "dependencies": {
    "@demo/web": "^0.1.0",
    "@demo/web-extra": ">=0.1.0"
  },
  "nested": {
    "peerDependencies": {
      "@demo/web": "^0.1.0"
    }
  }
}
"""


def test_set_version_restamps_sibling_peer_ranges_only(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ui = _write(repo, "packages/ts/ui/package.json", SIBLING_JSON)
    assert main(["versions", "--root", str(repo), "check"]) == 0
    set_version(discover(repo), "0.2.0")
    text = ui.read_text(encoding="utf-8")
    assert text == SIBLING_JSON.replace('"version": "0.1.0"', '"version": "0.2.0"').replace(
        '"@demo/web": "^0.1.0",\n    "react"', '"@demo/web": "^0.2.0",\n    "react"'
    )
    data = json.loads(text)
    assert data["peerDependencies"] == {"@demo/web": "^0.2.0", "react": "^19.0.0"}
    assert data["devDependencies"] == {"@demo/web": "0.1.0", "@demo/other": "~0.1.0"}
    assert data["dependencies"] == {"@demo/web": "^0.1.0", "@demo/web-extra": ">=0.1.0"}
    assert data["nested"]["peerDependencies"] == {"@demo/web": "^0.1.0"}
    capsys.readouterr()
    assert main(["versions", "--root", str(repo), "check"]) == 0

    ui.write_text(text.replace('"^0.2.0"', '"^0.1.0"'), encoding="utf-8")
    expected = "packages/ts/ui/package.json: @demo/web ^0.1.0"
    assert stale_internal_ranges(discover(repo), "0.2.0", root=repo) == [expected]
    assert stale_internal_ranges(discover(repo), "0.2.0") == [f"{ui}: @demo/web ^0.1.0"]
    assert main(["versions", "--root", str(repo), "check"]) == 1
    err = capsys.readouterr().err
    assert expected in err and str(repo) not in err


def test_mismatch_is_reported(repo: Path) -> None:
    _write(repo, "charts/demo-lib/Chart.yaml", CHART.replace("version: 0.1.0", "version: 0.2.0"))
    with pytest.raises(VersionError, match="disagree"):
        common_version(discover(repo))
    with pytest.raises(VersionError, match="no versioned"):
        common_version([])


@pytest.mark.parametrize(
    ("semver", "pep440"),
    [
        ("1.0.0", "1.0.0"),
        ("1.0.0-alpha", "1.0.0a0"),
        ("2.1.0-beta.3", "2.1.0b3"),
        ("1.0.0+build-7", "1.0.0+build.7"),
    ],
)
def test_pep440_mapping(semver: str, pep440: str) -> None:
    assert to_pep440(semver) == pep440
    assert comparable(f"v{semver}") == pep440


@pytest.mark.parametrize("bad", ["1.0", "01.0.0", "1.0.0-", "latest", ""])
def test_rejects_invalid_semver(bad: str) -> None:
    with pytest.raises(VersionError):
        parse_semver(bad)


def test_pre_release_without_pep440_equivalent(repo: Path) -> None:
    with pytest.raises(VersionError, match="PEP 440"):
        set_version(discover(repo), "1.0.0-dev.1")
    assert common_version(discover(repo)) == "0.1.0"


def test_set_version_errors_show_root_relative_paths(repo: Path) -> None:
    with pytest.raises(VersionError) as excinfo:
        set_version(discover(repo), "1.0.0-dev.1", root=repo)
    assert str(repo) not in str(excinfo.value)
    assert str(excinfo.value).startswith("packages/")


def test_cli_list_check_set(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = ["versions", "--root", str(repo)]
    assert main([*root, "list"]) == 0
    assert "packages/ts/web/package.json\tnode\t0.1.0" in capsys.readouterr().out
    assert main([*root, "check", "--expect", "v0.1.0"]) == 0
    assert main([*root, "check", "--expect", "0.2.0"]) == 1
    assert "expected 0.2.0" in capsys.readouterr().err
    assert main([*root, "--exclude", "charts/*", "set", "0.3.0"]) == 0
    assert "charts" not in capsys.readouterr().out
    assert main([*root, "check"]) == 1
    assert main([*root, "set", "nope"]) == 1


def _git(root: Path, *args: str) -> str:
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args]
    return subprocess.run(cmd, cwd=root, check=True, capture_output=True, text=True).stdout  # noqa: S603


def test_cli_set_stages_in_git(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    _write(repo, "packages/ts/untracked/package.json", '{"version": "0.0.1"}\n')
    assert main(["versions", "--root", str(repo), "set", "1.0.0", "--stage"]) == 0
    assert sorted(_git(repo, "diff", "--cached", "--name-only").split()) == [
        "charts/demo-lib/Chart.yaml",
        "packages/python/demo/pyproject.toml",
        "packages/python/legacy/pyproject.toml",
        "packages/ts/web/package.json",
    ]
    assert capsys.readouterr().out.count("\n") == 4
