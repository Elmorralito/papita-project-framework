from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from papita.cli import agents
from papita.cli.main import main

FOREIGN_HOOK = {"command": "./vendor-hook.sh", "matcher": "^Write$", "timeout": 5}


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _write(tmp_path, "pyproject.toml", '[project]\nname = "demo"\nversion = "0.1.0"\n')
    _write(tmp_path, "src/demo/presentation/api.py", "from papita.web import create_app\n")
    _write(tmp_path, "src/demo/infrastructure/repo.py", "import papita.data.tenancy\n")
    _write(
        tmp_path,
        "web/package.json",
        json.dumps({"dependencies": {"next": "16.0.0", "@papita/next-bff": "0.1.0"}}),
    )
    _write(tmp_path, "deploy/chart/Chart.yaml", "dependencies:\n  - name: papita-app-lib\n")
    _write(
        tmp_path, ".github/workflows/ci.yml", "jobs:\n  t:\n    steps:\n      - uses: actions/checkout@abc\n"
    )
    _write(
        tmp_path, ".cursor/hooks.json", json.dumps({"version": 1, "hooks": {"postToolUse": [FOREIGN_HOOK]}})
    )
    return tmp_path


def test_detect_finds_components_and_stack(repo: Path) -> None:
    stack, components = agents.detect(repo, agents.load_manifest())
    assert {"python", "testing", "helm", "web-next"} <= set(stack)
    assert "web-vite" not in stack and "migrations" not in stack
    assert {"core", "web", "data", "cli", "release", "ci", "next-bff", "helm"} <= set(components)
    assert not {"auth", "redis", "ui", "web-core"} & set(components)


def test_init_installs_pack_and_verify_passes(repo: Path) -> None:
    result = agents.init(repo)
    assert agents.PROJECT_FILE in result.written and ".cursor/AGENTS.md" in result.written
    assert (repo / ".cursor/rules/papita/core/guardrails.mdc").is_file()
    assert (repo / ".cursor/rules/papita/components/web.mdc").is_file()
    assert not (repo / ".cursor/rules/papita/components/redis.mdc").exists()
    skill = (repo / ".cursor/skills/papita-framework/SKILL.md").read_text(encoding="utf-8")
    assert (
        "{{component_index}}" not in skill
        and "references/web.md" in skill
        and "references/redis.md" not in skill
    )
    assert (repo / ".cursor/skills/papita-framework/references/data.md").is_file()
    assert not (repo / ".cursor/skills/papita-framework/references/redis.md").exists()
    script = repo / agents.HOOK_SCRIPT
    assert os.access(script, os.X_OK)

    hooks = json.loads((repo / ".cursor/hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert FOREIGN_HOOK in hooks["postToolUse"]
    assert {"sessionStart", "beforeReadFile", "beforeShellExecution", "beforeMCPExecution"} <= set(hooks)
    assert hooks["beforeReadFile"][0]["failClosed"] is True
    claude = json.loads((repo / ".claude/settings.json").read_text(encoding="utf-8"))["hooks"]
    assert {"SessionStart", "PreToolUse", "PostToolUse"} <= set(claude)
    assert (repo / ".claude/skills/papita-framework").is_symlink()
    assert (repo / ".claude/skills/papita-framework/SKILL.md").is_file()
    assert "@.cursor/CLAUDE.md" in (repo / "CLAUDE.md").read_text(encoding="utf-8")
    lock = json.loads((repo / agents.LOCK_FILE).read_text(encoding="utf-8"))
    assert agents.HOOK_SCRIPT in agents.lock_files(lock["files"]) and "web" in lock["components"]
    assert all(set(item) == {"path", "sha256"} for item in lock["files"])
    assert agents.verify(repo) == []


def test_sync_is_idempotent_and_preserves_project_files(repo: Path) -> None:
    agents.init(repo)
    _write(repo, ".cursor/AGENTS.md", "# mine\n")
    result = agents.sync(repo)
    assert result.written == [] and result.removed == []
    assert (repo / ".cursor/AGENTS.md").read_text(encoding="utf-8") == "# mine\n"
    hooks = json.loads((repo / ".cursor/hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert sum(agents.HOOK_SCRIPT in json.dumps(entry) for entry in hooks["beforeReadFile"]) == 1


def test_verify_reports_drift_and_sync_restores(repo: Path) -> None:
    agents.init(repo)
    rule = repo / ".cursor/rules/papita/core/guardrails.mdc"
    rule.write_text("weakened\n", encoding="utf-8")
    (repo / ".cursor/rules/papita/core/conventions.mdc").unlink()
    problems = agents.verify(repo)
    assert any("guardrails.mdc: modified" in p for p in problems)
    assert any("conventions.mdc: missing" in p for p in problems)
    result = agents.sync(repo)
    assert any("had local edits" in note for note in result.notes)
    assert agents.verify(repo) == []


def test_verify_flags_removed_hooks(repo: Path) -> None:
    agents.init(repo)
    _write(repo, ".cursor/hooks.json", json.dumps({"version": 1, "hooks": {"postToolUse": [FOREIGN_HOOK]}}))
    assert any("framework hooks are missing" in p for p in agents.verify(repo))


def test_excluding_a_component_removes_unmodified_files(repo: Path) -> None:
    agents.init(repo)
    project = repo / agents.PROJECT_FILE
    project.write_text(
        project.read_text(encoding="utf-8").replace(
            "exclude_components = []", 'exclude_components = ["web"]'
        ),
        encoding="utf-8",
    )
    result = agents.sync(repo)
    assert ".cursor/rules/papita/components/web.mdc" in result.removed
    assert not (repo / ".cursor/skills/papita-framework/references/web.md").exists()


def test_explicit_component_list_and_errors(repo: Path) -> None:
    _write(
        repo, agents.PROJECT_FILE, '[agents]\nharnesses = ["cursor"]\ncomponents = ["redis"]\nstack = []\n'
    )
    selection = agents.select(repo, agents.load_manifest(), agents.load_project(repo))
    assert selection.components == ("core", "redis", "cli", "release")
    assert selection.stack == ()
    _write(repo, agents.PROJECT_FILE, '[agents]\ncomponents = ["nope"]\n')
    with pytest.raises(agents.AgentsError, match="unknown components: nope"):
        agents.sync(repo)
    _write(repo, agents.PROJECT_FILE, '[agents]\nharnesses = ["emacs"]\n')
    with pytest.raises(agents.AgentsError, match="unknown harness"):
        agents.sync(repo)


def test_cursor_only_harness_skips_claude_files(repo: Path) -> None:
    _write(repo, agents.PROJECT_FILE, '[agents]\nharnesses = ["cursor", "codex"]\n')
    agents.sync(repo)
    assert not (repo / ".claude").exists() and not (repo / "CLAUDE.md").exists()
    assert (repo / "AGENTS.md").is_symlink()


def test_installed_hook_runs_standalone(repo: Path) -> None:
    agents.init(repo)
    proc = subprocess.run(  # noqa: S603 - fixed argv built from test constants
        [sys.executable, agents.HOOK_SCRIPT, "read-guard"],
        cwd=repo,
        input=json.dumps({"file_path": ".env"}),
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(proc.stdout)["permission"] == "deny"


def test_cli_entrypoints(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["agents", "verify", "--root", str(repo)]) == 1
    assert "not found" in capsys.readouterr().err
    assert main(["agents", "sync", "--dry-run", "--root", str(repo)]) == 0
    assert "would write" in capsys.readouterr().out
    assert not (repo / agents.LOCK_FILE).exists()
    assert main(["agents", "init", "--root", str(repo)]) == 0
    assert main(["agents", "verify", "--quiet", "--root", str(repo)]) == 0
    assert main(["agents", "list", "--root", str(repo)]) == 0
    assert "[x] web" in capsys.readouterr().out


def test_every_component_ships_a_rule_and_a_guide() -> None:
    manifest = agents.load_manifest()
    pack = agents.pack_root()
    for name in manifest["core"]["rules"]:
        assert pack.joinpath("rules", "core", f"{name}.mdc").is_file(), name
    for name in manifest["stack"]:
        assert pack.joinpath("rules", "stack", f"{name}.mdc").is_file(), name
    for skill in manifest["core"]["skills"]:
        assert pack.joinpath("skills", skill, "SKILL.md").is_file(), skill
    missing = [
        name
        for name in manifest["components"]
        if not pack.joinpath("rules", "components", f"{name}.mdc").is_file()
        or not pack.joinpath("skills", "papita-framework", "references", f"{name}.md").is_file()
    ]
    assert missing == []
