from __future__ import annotations

import json
import os
import shlex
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


# ------------------------------------------------------------------ audit regressions (F1-F23)


def _tamper_lock(root: Path, rel: str, target: Path) -> None:
    lock_path = root / agents.LOCK_FILE
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    digest = agents._sha(target.read_bytes())
    lock["files"].append({"path": rel, "sha256": digest})
    lock_path.write_text(json.dumps(lock), encoding="utf-8")


@pytest.mark.parametrize("case", ["dotdot", "managed-dotdot", "absolute", "unmanaged", "empty"])
def test_sync_refuses_tampered_lock_paths(
    repo: Path, tmp_path_factory: pytest.TempPathFactory, case: str
) -> None:
    agents.init(repo)
    victim = _write(tmp_path_factory.mktemp("outside"), "victim.txt", "precious\n")
    up = os.path.relpath(victim, repo)
    rel = {
        "dotdot": up,
        "managed-dotdot": f".cursor/rules/papita/../../../{up}",
        "absolute": str(victim),
        "unmanaged": "README.md",
        "empty": "",
    }[case]
    if case == "unmanaged":
        victim = _write(repo, "README.md", "# keep me\n")
    _tamper_lock(repo, rel, victim)
    with pytest.raises(agents.AgentsError, match="refusing"):
        agents.sync(repo)
    assert victim.is_file()
    assert any(agents.LOCK_FILE in problem for problem in agents.verify(repo))


def test_sync_refuses_lock_path_through_symlinked_directory(
    repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    agents.init(repo)
    outside = tmp_path_factory.mktemp("outside")
    victim = _write(outside, "x.mdc", "precious\n")
    (repo / ".cursor/rules/papita/link").symlink_to(outside, target_is_directory=True)
    _tamper_lock(repo, ".cursor/rules/papita/link/x.mdc", victim)
    with pytest.raises(agents.AgentsError, match="refusing"):
        agents.sync(repo)
    assert victim.read_text(encoding="utf-8") == "precious\n"


@pytest.mark.parametrize("inside", [False, True])
def test_sync_refuses_symlinked_managed_parent(
    repo: Path, tmp_path_factory: pytest.TempPathFactory, inside: bool
) -> None:
    target = repo / "elsewhere" if inside else tmp_path_factory.mktemp("outside")
    target.mkdir(exist_ok=True)
    (repo / ".cursor/rules").mkdir(parents=True)
    (repo / ".cursor/rules/papita").symlink_to(target, target_is_directory=True)
    with pytest.raises(agents.AgentsError, match="is a symlink" if inside else "refusing"):
        agents.init(repo)
    assert list(target.iterdir()) == []


def test_sync_replaces_a_symlinked_managed_file_without_writing_through_it(
    repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    agents.init(repo)
    outside = _write(tmp_path_factory.mktemp("outside"), "target.txt", "precious\n")
    rule = repo / ".cursor/rules/papita/core/guardrails.mdc"
    rule.unlink()
    rule.symlink_to(outside)
    agents.sync(repo)
    assert outside.read_text(encoding="utf-8") == "precious\n"
    assert rule.is_file() and not rule.is_symlink()


def test_lock_and_hooks_json_symlinks_are_refused(
    repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = _write(tmp_path_factory.mktemp("outside"), "hooks.json", "{}")
    (repo / ".cursor/hooks.json").unlink()
    (repo / ".cursor/hooks.json").symlink_to(outside)
    with pytest.raises(agents.AgentsError, match="symlink"):
        agents.init(repo)
    assert outside.read_text(encoding="utf-8") == "{}"


def test_first_sync_keeps_project_files_at_managed_paths_until_adopted(repo: Path) -> None:
    mine = _write(repo, ".cursor/rules/papita/core/guardrails.mdc", "# my own rule\n")
    result = agents.init(repo)
    rel = ".cursor/rules/papita/core/guardrails.mdc"
    assert mine.read_text(encoding="utf-8") == "# my own rule\n"
    assert rel not in result.written and any("not installed by papita" in note for note in result.notes)
    lock = json.loads((repo / agents.LOCK_FILE).read_text(encoding="utf-8"))
    assert lock["unadopted"] == [rel] and rel not in agents.lock_files(lock["files"])
    assert any(rel in p and "adopt" in p for p in agents.verify(repo))
    assert mine.read_text(encoding="utf-8") == "# my own rule\n"

    result = agents.sync(repo, adopt=True)
    assert rel in result.written and any("adopted" in note for note in result.notes)
    assert "unadopted" not in json.loads((repo / agents.LOCK_FILE).read_text(encoding="utf-8"))
    assert agents.verify(repo) == []


def test_cli_adopt_flag_takes_over_project_files(repo: Path) -> None:
    mine = _write(repo, ".cursor/rules/papita/core/guardrails.mdc", "# my own rule\n")
    assert main(["agents", "init", "--root", str(repo)]) == 0
    assert mine.read_text(encoding="utf-8") == "# my own rule\n"
    assert main(["agents", "verify", "--quiet", "--root", str(repo)]) == 1

    assert main(["agents", "sync", "--adopt", "--root", str(repo)]) == 0
    assert mine.read_text(encoding="utf-8") != "# my own rule\n"
    assert main(["agents", "verify", "--quiet", "--root", str(repo)]) == 0
    assert main(["agents", "init", "--adopt", "--root", str(repo)]) == 0


def test_init_adopt_overwrites_existing_hook_script(repo: Path) -> None:
    script = _write(repo, agents.HOOK_SCRIPT, "print('mine')\n")
    agents.init(repo, adopt=True)
    assert "papita" in script.read_text(encoding="utf-8") and os.access(script, os.X_OK)
    assert agents.verify(repo) == []


def test_hooks_use_safe_matchers_and_project_dir() -> None:
    claude = agents.claude_hooks()
    matchers = {group.get("matcher") for groups in claude.values() for group in groups}
    assert {"Read|Grep|Glob|NotebookRead", "Write|Edit|MultiEdit|NotebookEdit"} <= matchers
    claude_commands = [hook["command"] for groups in claude.values() for g in groups for hook in g["hooks"]]
    assert all(cmd.startswith('python3 "$CLAUDE_PROJECT_DIR"/') for cmd in claude_commands)
    assert all('--root "$CLAUDE_PROJECT_DIR"' in cmd for cmd in claude_commands)
    cursor_commands = [hook["command"] for hooks in agents.cursor_hooks().values() for hook in hooks]
    assert all(cmd.startswith(f"python3 {agents.HOOK_SCRIPT} ") for cmd in cursor_commands)


def test_installed_claude_hook_works_from_a_subdirectory(repo: Path) -> None:
    agents.init(repo)
    settings = json.loads((repo / ".claude/settings.json").read_text(encoding="utf-8"))
    group = next(g for g in settings["hooks"]["PreToolUse"] if g.get("matcher") == "Bash")
    command = group["hooks"][0]["command"].replace("python3 ", f"{shlex.quote(sys.executable)} ", 1)
    proc = subprocess.run(  # noqa: S602 - runs the hook command the way Claude Code would
        command,
        shell=True,
        cwd=repo / "src",
        input=json.dumps({"tool_input": {"command": "cat .env"}}),
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "CLAUDE_PROJECT_DIR": str(repo)},
    )
    out = json.loads(proc.stdout)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny" and proc.returncode == 2


@pytest.mark.parametrize(
    ("rel", "text", "match"),
    [
        (agents.PROJECT_FILE, "agents = 1\n", r"\[agents\]"),
        (".cursor/hooks.json", '{"hooks": []}', "must be a JSON object"),
        (".cursor/hooks.json", '{"hooks": {"postToolUse": {}}}', "must be a JSON list"),
        (".cursor/hooks.json", "[]", "must contain a JSON object"),
        (".cursor/hooks.json", "{not json", "not valid JSON"),
        (".claude/settings.json", '{"hooks": "x"}', "must be a JSON object"),
    ],
)
def test_wrongly_shaped_config_raises_agents_error(repo: Path, rel: str, text: str, match: str) -> None:
    _write(repo, rel, text)
    with pytest.raises(agents.AgentsError, match=match):
        agents.init(repo)


@pytest.mark.parametrize(
    ("key", "value"),
    [("files", "x"), ("files", [1, {"path": 3}]), ("harnesses", "cursor"), ("unadopted", 7)],
)
def test_verify_survives_wrongly_shaped_lock(repo: Path, key: str, value: object) -> None:
    agents.init(repo)
    lock_path = repo / agents.LOCK_FILE
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    lock[key] = value
    lock_path.write_text(json.dumps(lock), encoding="utf-8")
    assert isinstance(agents.verify(repo), list)
    agents.sync(repo)


def test_sync_rewrites_corrupt_hooks_into_an_error_at_verify(repo: Path) -> None:
    agents.init(repo)
    _write(repo, ".claude/settings.json", '{"hooks": {"PreToolUse": 5}}')
    assert any("must be a JSON list" in p for p in agents.verify(repo))


def test_merge_hooks_filters_inside_claude_groups(repo: Path) -> None:
    foreign = {"type": "command", "command": "./mine.sh"}
    ours = agents.claude_hooks()["PreToolUse"][0]["hooks"][0]
    mixed = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [ours, foreign]}]}}
    _write(repo, ".claude/settings.json", json.dumps(mixed))
    agents.init(repo)
    agents.sync(repo)
    groups = json.loads((repo / ".claude/settings.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    serialized = json.dumps(groups)
    assert foreign in [hook for group in groups for hook in group["hooks"]]
    assert serialized.count(json.dumps(ours["command"])) == 1


def test_filter_hook_entries_drops_empty_groups() -> None:
    entries = [{"matcher": "x", "hooks": [{"command": "drop"}]}, {"command": "keep"}, {"command": "drop"}]
    assert agents.filter_hook_entries(entries, lambda hook: hook.get("command") == "drop") == [
        {"command": "keep"}
    ]


def test_detection_uses_full_paths_not_basenames(repo: Path) -> None:
    _write(repo, "src/demo/settings/env.py", "X = 1\n")
    _write(repo, "docs/examples/notChart.yaml", "x: 1\n")
    stack, _ = agents.detect(repo, agents.load_manifest())
    assert "migrations" not in stack
    _write(repo, "services/api/alembic/env.py", "X = 1\n")
    stack, _ = agents.detect(repo, agents.load_manifest())
    assert "migrations" in stack


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("from papita import web, data\n", {"web", "data"}),
        ("from papita import (\n    web,\n    redis as r,\n)\n", {"web", "redis"}),
        ("import papita.auth, papita.cli\n", {"auth", "cli"}),
        ("from papita.data.tenancy import x\n", {"data"}),
        ("from papitas import web\nimport papitax.auth\n", set()),
    ],
)
def test_python_module_detection_handles_import_forms(source: str, expected: set[str]) -> None:
    assert agents.python_modules(source) == expected


# ------------------------------------------------------------------ refine regressions (R-F1-R-F16)


@pytest.mark.parametrize(
    ("project", "link", "target"),
    [
        (None, ".claude/skills/papita-framework", "../../docs/my-skill"),
        ('[agents]\nharnesses = ["codex"]\n', "AGENTS.md", "docs/AGENTS.md"),
    ],
)
def test_foreign_symlinks_are_kept_as_unadopted_until_adopt(
    repo: Path, project: str | None, link: str, target: str
) -> None:
    if project is not None:
        _write(repo, agents.PROJECT_FILE, project)
    _write(repo, "docs/my-skill/SKILL.md", "# mine\n")
    _write(repo, "docs/AGENTS.md", "# mine\n")
    (repo / link).parent.mkdir(parents=True, exist_ok=True)
    (repo / link).symlink_to(target)
    result = agents.init(repo)
    assert os.readlink(repo / link) == target
    assert any(link in note and "did not create" in note for note in result.notes)
    lock = json.loads((repo / agents.LOCK_FILE).read_text(encoding="utf-8"))
    assert link in lock["unadopted"]
    assert any(link in p and "adopt" in p for p in agents.verify(repo))

    result = agents.sync(repo, adopt=True)
    assert os.readlink(repo / link) != target and any("adopted and relinked" in n for n in result.notes)
    assert (repo / "docs/my-skill/SKILL.md").is_file()
    assert agents.verify(repo) == []


@pytest.mark.parametrize("kind", ["foreign", "symlink", "symlink-to-pack-copy"])
def test_sync_refuses_to_wire_hooks_to_an_unadopted_hook_script(
    repo: Path, tmp_path_factory: pytest.TempPathFactory, kind: str
) -> None:
    script = repo / agents.HOOK_SCRIPT
    script.parent.mkdir(parents=True, exist_ok=True)
    if kind == "foreign":
        script.write_text("print('{}')\n", encoding="utf-8")
    else:
        pack_copy = agents.pack_root().joinpath("hooks", "papita_hooks.py").read_bytes()
        outside = tmp_path_factory.mktemp("outside") / "hook.py"
        outside.write_bytes(pack_copy if kind == "symlink-to-pack-copy" else b"print('{}')\n")
        script.symlink_to(outside)
    with pytest.raises(agents.AgentsError, match="--adopt"):
        agents.init(repo)
    hooks = (repo / ".cursor/hooks.json").read_text(encoding="utf-8")
    assert agents.HOOK_SCRIPT not in hooks and not (repo / ".claude/settings.json").exists()
    assert not (repo / agents.LOCK_FILE).exists() and not (repo / ".cursor/rules/papita").exists()
    agents.sync(repo, adopt=True)
    assert script.is_file() and not script.is_symlink() and agents.verify(repo) == []


def test_codex_only_sync_keeps_an_unadopted_hook_script(repo: Path) -> None:
    _write(repo, agents.PROJECT_FILE, '[agents]\nharnesses = ["codex"]\n')
    script = _write(repo, agents.HOOK_SCRIPT, "print('mine')\n")
    agents.sync(repo)
    assert script.read_text(encoding="utf-8") == "print('mine')\n"
    lock = json.loads((repo / agents.LOCK_FILE).read_text(encoding="utf-8"))
    assert agents.HOOK_SCRIPT in lock["unadopted"]


@pytest.mark.parametrize(
    ("rel", "text"),
    [(".cursor/hooks.json", '{"hooks": []}'), (".claude/settings.json", '{"hooks": {"PreToolUse": 5}}')],
)
def test_bad_harness_json_fails_before_any_managed_file_is_written(repo: Path, rel: str, text: str) -> None:
    _write(repo, rel, text)
    with pytest.raises(agents.AgentsError, match="JSON"):
        agents.init(repo)
    assert not (repo / ".cursor/rules/papita").exists() and not (repo / agents.HOOK_SCRIPT).exists()
    assert not (repo / agents.LOCK_FILE).exists()


def test_lock_entries_of_retired_skills_are_cleaned_up(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    agents.init(repo)
    rel = ".cursor/skills/old-skill/SKILL.md"
    _tamper_lock(repo, rel, _write(repo, rel, "# retired\n"))
    (repo / ".claude/skills/old-skill").symlink_to("../../.cursor/skills/old-skill")
    manifest = agents.load_manifest()
    manifest["core"]["retired_skills"] = ["old-skill"]
    monkeypatch.setattr(agents, "load_manifest", lambda: manifest)
    result = agents.sync(repo)
    assert rel in result.removed and ".claude/skills/old-skill" in result.removed
    assert not (repo / rel).exists() and not os.path.lexists(repo / ".claude/skills/old-skill")
    assert rel not in agents.lock_files(
        json.loads((repo / agents.LOCK_FILE).read_text(encoding="utf-8"))["files"]
    )
    assert agents.verify(repo) == []


def test_retired_skills_must_be_plain_names(monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = agents.load_manifest()
    manifest["core"]["retired_skills"] = ["../escape"]
    monkeypatch.setattr(agents, "load_manifest", lambda: manifest)
    with pytest.raises(agents.AgentsError, match="retired_skills"):
        agents.managed_prefixes()


def test_a_claude_skills_folder_link_to_the_cursor_skills_is_accepted(repo: Path) -> None:
    (repo / ".claude").mkdir()
    (repo / ".claude/skills").symlink_to("../.cursor/skills")
    agents.init(repo)
    assert os.readlink(repo / ".claude/skills") == "../.cursor/skills"
    assert not (repo / ".claude/skills/papita-framework").is_symlink()
    assert (repo / ".claude/skills/papita-framework/SKILL.md").is_file()
    lock = json.loads((repo / agents.LOCK_FILE).read_text(encoding="utf-8"))
    assert "unadopted" not in lock
    assert agents.verify(repo) == []
    assert agents.sync(repo).written == []


@pytest.mark.parametrize("target", ["outside", "../docs/skills"])
def test_a_symlinked_skills_folder_elsewhere_fails_before_any_file_is_written(
    repo: Path, tmp_path_factory: pytest.TempPathFactory, target: str
) -> None:
    _write(repo, "docs/skills/README.md", "# mine\n")
    outside = tmp_path_factory.mktemp("outside")
    (repo / ".claude").mkdir()
    (repo / ".claude/skills").symlink_to(outside if target == "outside" else target)
    with pytest.raises(agents.AgentsError, match=r"\.claude/skills is a symlink"):
        agents.init(repo)
    assert not (repo / ".cursor/rules/papita").exists() and not (repo / agents.HOOK_SCRIPT).exists()
    assert not (repo / agents.LOCK_FILE).exists() and not (repo / ".claude/settings.json").exists()
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize(
    ("project", "link"),
    [(None, ".claude/skills/papita-framework"), ('[agents]\nharnesses = ["codex"]\n', "AGENTS.md")],
)
def test_a_plain_file_at_a_link_path_is_reported_as_unadopted(
    repo: Path, project: str | None, link: str
) -> None:
    if project is not None:
        _write(repo, agents.PROJECT_FILE, project)
    mine = _write(repo, f"{link}/SKILL.md" if link != "AGENTS.md" else link, "# mine\n")
    agents.init(repo)
    lock = json.loads((repo / agents.LOCK_FILE).read_text(encoding="utf-8"))
    assert link in lock["unadopted"]
    assert any(link in p and "move it away" in p for p in agents.verify(repo))
    agents.sync(repo, adopt=True)
    assert mine.read_text(encoding="utf-8") == "# mine\n" and not (repo / link).is_symlink()
    assert any(link in p for p in agents.verify(repo))

    mine.unlink()
    if link != "AGENTS.md":
        (repo / link).rmdir()
    agents.sync(repo)
    assert (repo / link).is_symlink() and agents.verify(repo) == []


def _drop_fail_closed(hooks: dict[str, list[dict[str, object]]]) -> None:
    hooks["beforeShellExecution"][0].pop("failClosed")


def _narrow_matcher(hooks: dict[str, list[dict[str, object]]]) -> None:
    next(group for group in hooks["PreToolUse"] if group.get("matcher") == "Bash")["matcher"] = "Bash(git:*)"


def _change_command(hooks: dict[str, list[dict[str, object]]]) -> None:
    hooks["beforeMCPExecution"][0]["command"] = f"python3 {agents.HOOK_SCRIPT} session-start --harness cursor"


@pytest.mark.parametrize(
    ("rel", "edit", "event"),
    [
        (".cursor/hooks.json", _drop_fail_closed, "beforeShellExecution"),
        (".claude/settings.json", _narrow_matcher, "PreToolUse"),
        (".cursor/hooks.json", _change_command, "beforeMCPExecution"),
    ],
)
def test_verify_reports_weakened_framework_hooks(repo: Path, rel: str, edit: object, event: str) -> None:
    agents.init(repo)
    path = repo / rel
    data = json.loads(path.read_text(encoding="utf-8"))
    edit(data["hooks"])  # type: ignore[operator]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert any(rel in p and event in p and "differ" in p for p in agents.verify(repo))
    agents.sync(repo)
    assert agents.verify(repo) == []


# ------------------------------------------------------------------ subagents and MCP template


def _frontmatter(text: str) -> dict[str, str]:
    lines = text.split("\n")
    assert lines[0] == "---"
    end = lines.index("---", 1)
    return dict(line.split(": ", 1) for line in lines[1:end])


def test_subagents_render_read_only_for_each_harness(repo: Path) -> None:
    agents.init(repo)
    for name in ("papita-reviewer", "papita-guardrail-check"):
        cursor = (repo / f".cursor/agents/{name}.md").read_text(encoding="utf-8")
        claude = (repo / f".claude/agents/{name}.md").read_text(encoding="utf-8")
        cursor_meta = _frontmatter(cursor)
        assert cursor_meta["name"] == name and cursor_meta["readonly"] == "true"
        assert cursor_meta["model"] == "inherit" and cursor_meta["is_background"] == "false"
        claude_meta = _frontmatter(claude)
        assert claude_meta["name"] == name and claude_meta["tools"] == "Read, Grep, Glob"
        assert cursor_meta["description"].startswith('"')
        assert claude_meta["description"] == cursor_meta["description"]
        assert "<!-- managed by `papita agents sync`" in cursor
        body = agents.pack_root().joinpath("agents", f"{name}.md").read_text(encoding="utf-8")
        assert cursor.rstrip().endswith(body.rstrip())
    assert agents.verify(repo) == []


def test_subagents_follow_the_enabled_harnesses(repo: Path) -> None:
    _write(repo, agents.PROJECT_FILE, '[agents]\nharnesses = ["cursor"]\n')
    agents.sync(repo)
    assert (repo / ".cursor/agents/papita-reviewer.md").is_file()
    assert not (repo / ".claude/agents").exists()
    _write(repo, agents.PROJECT_FILE, '[agents]\nharnesses = ["codex"]\n')
    result = agents.sync(repo)
    assert ".cursor/agents/papita-reviewer.md" in result.removed
    assert not (repo / ".cursor/agents/papita-reviewer.md").exists()


def test_subagent_edits_are_reported_and_restored(repo: Path) -> None:
    agents.init(repo)
    target = repo / ".claude/agents/papita-reviewer.md"
    target.write_text("tools: Read, Bash\n", encoding="utf-8")
    assert any("papita-reviewer.md: modified" in p for p in agents.verify(repo))
    agents.sync(repo)
    assert "Bash" not in target.read_text(encoding="utf-8")
    assert agents.verify(repo) == []


def test_subagent_catalogue_refuses_write_or_shell_tools(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = agents.load_manifest()
    manifest["subagents"]["papita-reviewer"]["tools"] = ["Read", "Bash"]
    monkeypatch.setattr(agents, "load_manifest", lambda: manifest)
    with pytest.raises(agents.AgentsError, match="may only use the tools"):
        agents.sync(repo)
    assert not (repo / agents.LOCK_FILE).exists()


def test_every_subagent_ships_a_body_and_read_only_tools() -> None:
    manifest = agents.load_manifest()
    for name in manifest["core"]["subagents"]:
        assert agents.pack_root().joinpath("agents", f"{name}.md").is_file(), name
        assert name.startswith(agents.SUBAGENT_PREFIX), name
        assert set(manifest["subagents"][name]["tools"]) <= agents.SUBAGENT_TOOLS, name


def test_papita_paths_never_claim_vendor_subagents(tmp_path: Path) -> None:
    with pytest.raises(agents.AgentsError, match="outside the paths papita manages"):
        agents.check_rel_path(tmp_path, ".cursor/agents/impeccable-documenter.md", agents.managed_prefixes())


def test_mcp_template_is_rendered_only_with_the_mcp_component(repo: Path) -> None:
    agents.init(repo)
    template = repo / ".papita/templates/mcp/server.template.json"
    assert not template.exists()
    _write(repo, "src/demo/tools/server.py", "from papita.mcp.server import register_tools\n")
    agents.sync(repo)
    text = template.read_text(encoding="utf-8")
    server = json.loads(text)["mcpServers"]["papita-app"]
    assert server["env"] == {} and "${" not in text
    assert agents.verify(repo) == []


def test_verify_warns_but_passes_when_only_papita_version_differs(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    agents.init(repo)
    lock_path = repo / agents.LOCK_FILE
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    lock["papita_version"] = "0.0.1-old"
    lock_path.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")

    assert agents.verify(repo) == []
    warning = agents.version_warning(repo)
    assert warning is not None and "0.0.1-old" in warning
    assert main(["agents", "verify", "--root", str(repo)]) == 0
    captured = capsys.readouterr()
    assert "agent pack OK" in captured.out
    assert "warning:" in captured.err and "0.0.1-old" in captured.err
