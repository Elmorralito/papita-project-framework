from __future__ import annotations

import datetime as dt
import json
import subprocess
from pathlib import Path

import pytest

from papita.cli.main import main
from papita.cli.release import (
    CHANGELOG_FLAG,
    bump,
    parse_commit,
    plan_release,
    prepare_release,
    render_notes,
)
from papita.cli.versions import VersionError, common_version, discover

TODAY = dt.date(2026, 1, 2)


def _git(root: Path, *args: str) -> str:
    cmd = ["git", *args]
    return subprocess.run(cmd, cwd=root, check=True, capture_output=True, text=True).stdout  # noqa: S603


def _commit(root: Path, message: str) -> None:
    marker = root / "notes.txt"
    marker.write_text(marker.read_text() + message if marker.exists() else message, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)


@pytest.fixture(params=["sha1", "sha256"])
def repo(tmp_path: Path, request: pytest.FixtureRequest) -> Path:
    _git(tmp_path, "init", "-q", "-b", "main", f"--object-format={request.param}")
    _git(tmp_path, "config", "user.name", "Release Bot")
    _git(tmp_path, "config", "user.email", "release@example.com")
    _git(tmp_path, "config", "tag.gpgSign", "false")
    _git(tmp_path, "config", "commit.gpgSign", "false")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.0.0"\n', encoding="utf-8"
    )
    (tmp_path / "package.json").write_text(
        '{\n  "name": "demo",\n  "version": "0.0.0"\n}\n', encoding="utf-8"
    )
    (tmp_path / "CHANGELOG.md").write_text(f"# Changelog\n\n{CHANGELOG_FLAG}\n", encoding="utf-8")
    _commit(tmp_path, "chore: initial commit")
    return tmp_path


def test_parse_commit() -> None:
    commit = parse_commit("a" * 64, "feat(web)!: drop legacy header\n\nbody")
    assert commit is not None
    assert (commit.type, commit.scope, commit.subject, commit.breaking, commit.level) == (
        "feat",
        "web",
        "drop legacy header",
        True,
        "major",
    )
    footer = parse_commit("b", "fix: x\n\nBREAKING CHANGE: callers must pass y")
    assert footer is not None and footer.breaking
    assert parse_commit("c", "Merge branch 'main'") is None
    docs = parse_commit("d", "docs: typo")
    assert docs is not None and docs.level is None


@pytest.mark.parametrize(
    ("version", "level", "expected"),
    [
        ("0.3.1", "major", "0.4.0"),
        ("1.3.1", "major", "2.0.0"),
        ("1.3.1", "minor", "1.4.0"),
        ("1.3.1", "patch", "1.3.2"),
    ],
)
def test_bump(version: str, level: str, expected: str) -> None:
    assert bump(version, level) == expected


def test_release_stamps_copier_framework_version_in_the_release_commit(repo: Path) -> None:
    (repo / "copier.yml").write_text(
        'framework_version:\n  type: str\n  default: "0.0.0"\n\nframework_commit:\n  default: "0"\n',
        encoding="utf-8",
    )
    _commit(repo, "feat(cli): add copier version stamp")
    plan = prepare_release(repo, today=TODAY)
    assert plan.version == "0.1.0"
    assert (
        (repo / "copier.yml")
        .read_text(encoding="utf-8")
        .startswith('framework_version:\n  type: str\n  default: "0.1.0"\n')
    )
    assert common_version(discover(repo)) == "0.1.0"
    assert _git(repo, "status", "--porcelain").strip() == ""
    assert "copier.yml" in _git(repo, "show", "--name-only", "--format=", "HEAD")


def test_first_release_then_nothing_to_do(repo: Path) -> None:
    _commit(repo, "feat(cli): add versions command")
    _commit(repo, "fix: handle empty repos")
    _commit(repo, "not a conventional commit")
    plan = prepare_release(repo, today=TODAY)
    assert (plan.version, plan.tag, plan.previous) == ("0.1.0", "v0.1.0", None)
    assert common_version(discover(repo)) == "0.1.0"
    assert _git(repo, "log", "-1", "--format=%s").strip() == "chore(release): v0.1.0"
    assert _git(repo, "cat-file", "-t", "v0.1.0").strip() == "tag"
    assert _git(repo, "status", "--porcelain").strip() == ""
    changelog = (repo / "CHANGELOG.md").read_text()
    assert (
        f"{CHANGELOG_FLAG}\n\n## v0.1.0 (2026-01-02)\n\n### Features\n\n- **cli:** add versions command (`"
        in changelog
    )
    assert "### Bug fixes\n\n- handle empty repos" in changelog
    assert "conventional" not in changelog
    assert "initial commit" not in changelog
    again = plan_release(repo)
    assert (again.version, again.previous) == (None, "0.1.0")
    assert "release=false" in again.outputs()


def test_breaking_change_is_capped_below_one(repo: Path) -> None:
    _commit(repo, "feat: first")
    prepare_release(repo, today=TODAY)
    _commit(repo, "feat!: rename settings")
    plan = prepare_release(repo, today=TODAY)
    assert plan.version == "0.2.0"
    assert "### Breaking changes\n\n- rename settings" in render_notes(plan)
    changelog = (repo / "CHANGELOG.md").read_text()
    assert changelog.index("## v0.2.0") < changelog.index("## v0.1.0")


def test_major_after_one_and_patch(repo: Path) -> None:
    _commit(repo, "feat: first")
    _git(repo, "tag", "v1.0.0")
    _commit(repo, "perf: faster")
    assert plan_release(repo).version == "1.0.1"
    _commit(repo, "fix: x\n\nBREAKING CHANGE: y")
    assert plan_release(repo).version == "2.0.0"


def test_prerelease_numbering_and_promotion(repo: Path) -> None:
    _commit(repo, "feat: first")
    prepare_release(repo, today=TODAY)
    _commit(repo, "feat: second")
    rc1 = prepare_release(repo, prerelease=True, today=TODAY)
    assert rc1.version == "0.2.0-rc.1"
    assert json.loads((repo / "package.json").read_text())["version"] == "0.2.0-rc.1"
    assert 'version = "0.2.0rc1"' in (repo / "pyproject.toml").read_text()
    _commit(repo, "fix: third")
    assert prepare_release(repo, prerelease=True, today=TODAY).version == "0.2.0-rc.2"
    assert plan_release(repo, prerelease=True, channel="beta").version == "0.2.0-beta.1"
    stable = prepare_release(repo, today=TODAY)
    assert (stable.version, stable.previous) == ("0.2.0", "0.2.0-rc.2")
    assert "- second" in render_notes(stable)


def test_refuses_dirty_tree_bad_channel_and_missing_marker(repo: Path) -> None:
    _commit(repo, "feat: first")
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "0.0.1"\n', encoding="utf-8")
    with pytest.raises(VersionError, match="uncommitted"):
        prepare_release(repo)
    _git(repo, "checkout", "--", "pyproject.toml")
    with pytest.raises(VersionError, match="channel"):
        plan_release(repo, prerelease=True, channel="dev")
    (repo / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "docs: drop marker")
    with pytest.raises(VersionError, match="marker"):
        prepare_release(repo)


def test_changelog_is_validated_before_stamping(repo: Path) -> None:
    _commit(repo, "feat: first")
    (repo / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "docs: drop marker")
    with pytest.raises(VersionError, match="marker"):
        prepare_release(repo)
    assert _git(repo, "status", "--porcelain").strip() == ""
    outside = repo.parent / f"{repo.name}-outside.md"
    for changelog in (f"../{outside.name}", str(outside)):
        with pytest.raises(VersionError, match="inside the repository"):
            prepare_release(repo, changelog=changelog)
        assert not outside.exists()
        assert _git(repo, "status", "--porcelain").strip() == ""


def test_cli_notes_file_is_relative_to_root(
    repo: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit(repo, "feat: notes")
    elsewhere = tmp_path_factory.mktemp("cwd")
    monkeypatch.chdir(elsewhere)
    assert main(["release", "plan", "--root", str(repo), "--notes-file", "release-notes.md"]) == 0
    assert "- notes" in (repo / "release-notes.md").read_text(encoding="utf-8")
    assert not (elsewhere / "release-notes.md").exists()


def test_unwritable_notes_file_fails_before_the_release_is_cut(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(repo, "feat: first")
    (repo / "notes-dir").mkdir()
    head = _git(repo, "rev-parse", "HEAD")
    assert main(["release", "prepare", "--root", str(repo), "--notes-file", "notes-dir"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("papita release: ") and "Traceback" not in err
    assert _git(repo, "rev-parse", "HEAD") == head
    assert _git(repo, "tag").strip() == ""
    assert _git(repo, "status", "--porcelain", "--untracked-files=no").strip() == ""
    assert main(["release", "prepare", "--root", str(repo), "--notes-file", "notes.md"]) == 0
    assert "- first" in (repo / "notes.md").read_text(encoding="utf-8")
    assert _git(repo, "tag").strip() == "v0.1.0"


def test_base_is_latest_stable_tag(repo: Path) -> None:
    _commit(repo, "feat: first")
    _git(repo, "tag", "v0.1.0-rc.1")
    _git(repo, "tag", "v0.1.0")
    _git(repo, "tag", "not-a-version")
    _commit(repo, "fix: later")
    assert plan_release(repo).version == "0.1.1"


def test_target_tag_on_another_branch_is_an_error(repo: Path) -> None:
    _git(repo, "checkout", "-q", "-b", "side")
    _commit(repo, "feat: side work")
    _git(repo, "tag", "v0.1.0")
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "feat: main work")
    with pytest.raises(VersionError, match="already exists"):
        plan_release(repo)


def _write_example_refresh(repo: Path, body: str) -> None:
    script = repo / "scripts" / "check-template-drift.sh"
    script.parent.mkdir()
    script.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + body, encoding="utf-8")
    script.chmod(0o755)


def test_release_regenerates_the_example_after_stamping(repo: Path) -> None:
    (repo / "copier.yml").write_text(
        'framework_version:\n  type: str\n  default: "0.0.0"\n',
        encoding="utf-8",
    )
    _write_example_refresh(
        repo,
        """
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
[ "${1:-}" = --update ] || { echo "expected --update" >&2; exit 1; }
version="$(sed -n 's/^  default: "\\(.*\\)"/\\1/p' "$root/copier.yml" | head -n 1)"
mkdir -p "$root/examples/minimal-app"
printf 'framework_version: %s\\n' "$version" >"$root/examples/minimal-app/.copier-answers.yml"
""",
    )
    (repo / "examples" / "minimal-app").mkdir(parents=True)
    (repo / "examples" / "minimal-app" / ".copier-answers.yml").write_text(
        "framework_version: 0.0.0\n", encoding="utf-8"
    )
    _commit(repo, "feat(cli): stamp copier and refresh the example")
    plan = prepare_release(repo, today=TODAY)
    assert plan.version == "0.1.0"
    assert (repo / "examples" / "minimal-app" / ".copier-answers.yml").read_text(encoding="utf-8") == (
        "framework_version: 0.1.0\n"
    )
    names = _git(repo, "show", "--name-only", "--format=", "HEAD")
    assert "examples/minimal-app/.copier-answers.yml" in names
    assert _git(repo, "status", "--porcelain").strip() == ""


def test_release_stops_when_the_example_refresh_fails(repo: Path) -> None:
    _write_example_refresh(repo, 'echo "copier is not on PATH" >&2\nexit 1\n')
    _commit(repo, "feat: first")
    head = _git(repo, "rev-parse", "HEAD")
    with pytest.raises(VersionError, match="regenerate examples/minimal-app"):
        prepare_release(repo, today=TODAY)
    assert _git(repo, "rev-parse", "HEAD") == head
    assert _git(repo, "tag").strip() == ""


def test_cli_plan_and_prepare(repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _commit(repo, "feat(ui): add button")
    notes = tmp_path / "notes.md"
    assert main(["release", "plan", "--root", str(repo), "--notes-file", str(notes)]) == 0
    out = capsys.readouterr().out
    assert "release=true\nversion=0.1.0\ntag=v0.1.0\n" in out
    assert "add button" not in out
    assert "- **ui:** add button" in notes.read_text()
    assert _git(repo, "tag").strip() == ""
    assert main(["release", "prepare", "--root", str(repo)]) == 0
    assert "tag=v0.1.0" in capsys.readouterr().out
    assert _git(repo, "tag").strip() == "v0.1.0"
    assert main(["release", "plan", "--root", str(repo), "--prerelease", "--channel", "dev"]) == 1
    assert "channel" in capsys.readouterr().err
