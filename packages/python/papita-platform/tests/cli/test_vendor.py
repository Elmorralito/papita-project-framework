from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import stat
import zipfile
from pathlib import Path
from typing import IO, Any

import pytest

from papita.cli import agents, vendor
from papita.cli.main import main

MARKER = "skills/impeccable/scripts/impeccable"
LICENSE_TEXT = b"Apache License\nVersion 2.0\n"


def _hook_cmd(prefix: str) -> str:
    return f'[ ! -f "{prefix}/{MARKER}" ] || "{prefix}/{MARKER}" hook'


def _zip(
    extra: dict[str, bytes] | None = None,
    *,
    symlink: str | None = None,
    replace: dict[str, bytes | None] | None = None,
) -> bytes:
    """Build a pack archive; ``replace`` swaps (or, with ``None``, drops) a standard member."""
    replace = replace or {}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:

        def put(name: str | zipfile.ZipInfo, data: str | bytes) -> None:
            key = name if isinstance(name, str) else name.filename
            if key not in replace:
                bundle.writestr(name, data)
            elif replace[key] is not None:
                bundle.writestr(name, replace[key] or b"")

        for harness in (".cursor", ".claude"):
            put(f"{harness}/skills/impeccable/SKILL.md", "---\nname: impeccable\n---\n")
            put(f"{harness}/skills/impeccable/reference/audit.md", "# audit\n")
            launcher = zipfile.ZipInfo(f"{harness}/skills/impeccable/scripts/impeccable")
            launcher.external_attr = (stat.S_IFREG | 0o755) << 16
            put(launcher, "#!/bin/sh\nexit 0\n")
            put(f"{harness}/agents/impeccable-documenter.md", "# documenter\n")
            put(f"{harness}/agents/other-agent.md", "# not ours\n")
        cursor_hooks = {
            "version": 1,
            "hooks": {"postToolUse": [{"command": _hook_cmd(".cursor"), "matcher": "^Write$"}]},
        }
        put(".cursor/hooks.json", json.dumps(cursor_hooks))
        claude_hooks = {
            "description": "upstream",
            "hooks": {
                "Stop": [
                    {"hooks": [{"type": "command", "command": _hook_cmd("${CLAUDE_PROJECT_DIR}/.claude")}]}
                ]
            },
        }
        put(".claude/settings.json", json.dumps(claude_hooks))
        put(".gemini/skills/impeccable/SKILL.md", "skipped")
        for name, data in (extra or {}).items():
            bundle.writestr(name, data)
        if symlink:
            link = zipfile.ZipInfo(symlink)
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            bundle.writestr(link, "/etc/passwd")
    return buffer.getvalue()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _catalogue(archive: bytes, *, size: bool = True) -> dict[str, Any]:
    spec = vendor.load_packs()["impeccable"]
    return {
        "impeccable": {
            **spec,
            "version": "9.9.9",
            "archive_sha256": _sha(archive),
            "archive_size": len(archive) if size else None,
            "license_sha256": _sha(LICENSE_TEXT),
        }
    }


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "web").mkdir()
    (tmp_path / "web/package.json").write_text(
        json.dumps({"dependencies": {"@papita/ui": "0.1.0"}}), encoding="utf-8"
    )
    agents.init(tmp_path)
    return tmp_path


def _files(tmp: Path, archive: bytes) -> tuple[Path, Path]:
    zip_path, lic = tmp / "pack.zip", tmp / "LICENSE.upstream"
    zip_path.write_bytes(archive)
    lic.write_bytes(LICENSE_TEXT)
    return zip_path, lic


def _install(repo: Path, archive: bytes, **kwargs: Any) -> vendor.VendorResult:
    pin = vendor.resolve_pin("impeccable", catalogue=_catalogue(archive))
    zip_path, lic = _files(repo.parent, archive)
    return vendor.install(repo, pin, archive=zip_path, license_file=lic, **kwargs)


def test_standard_pin_is_a_stable_https_release() -> None:
    pin = vendor.resolve_pin("impeccable")
    assert re.fullmatch(r"\d+\.\d+\.\d+", pin.version), "standard pins are stable releases"
    assert pin.tag == f"skill-v{pin.version}"
    assert pin.archive_url.startswith("https://github.com/") and pin.tag in pin.archive_url
    assert pin.license_url.startswith("https://") and pin.tag in pin.license_url
    assert re.fullmatch(r"[0-9a-f]{64}", pin.archive_sha256) and re.fullmatch(
        r"[0-9a-f]{64}", pin.license_sha256
    )
    assert pin.license == "Apache-2.0" and set(pin.harnesses) == {"cursor", "claude"}


def test_design_component_is_detected_with_its_skill(repo: Path) -> None:
    lock = agents.read_lock(repo)
    assert "design" in lock["components"]
    assert (repo / ".cursor/skills/ui-heuristics/SKILL.md").is_file()
    assert (repo / ".cursor/skills/papita-framework/references/design.md").is_file()
    assert (repo / ".claude/skills/ui-heuristics").is_symlink()


def test_install_extracts_only_selected_trees_and_merges_hooks(repo: Path) -> None:
    result = _install(repo, _zip())
    launcher = repo / ".cursor" / MARKER
    assert launcher.is_file() and launcher.stat().st_mode & 0o111
    assert (repo / ".cursor/agents/impeccable-documenter.md").is_file()
    assert not (repo / ".cursor/agents/other-agent.md").exists()
    assert not (repo / ".gemini").exists()
    assert (repo / ".cursor/skills/impeccable/LICENSE").read_bytes() == LICENSE_TEXT
    assert (repo / ".claude/skills/impeccable/LICENSE").read_bytes() == LICENSE_TEXT

    cursor = json.loads((repo / ".cursor/hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert any(MARKER in json.dumps(e) for e in cursor["postToolUse"])
    assert any(agents.HOOK_SCRIPT in json.dumps(e) for e in cursor["postToolUse"])
    claude = json.loads((repo / ".claude/settings.json").read_text(encoding="utf-8"))
    assert "description" not in claude and any(MARKER in json.dumps(e) for e in claude["hooks"]["Stop"])
    assert ".impeccable/config.local.json" in (repo / ".gitignore").read_text(encoding="utf-8")

    entry = agents.read_lock(repo)["vendor"]["impeccable"]
    assert entry["version"] == "9.9.9" and entry["harnesses"] == ["cursor", "claude"]
    assert ".cursor/skills/impeccable/LICENSE" in agents.lock_files(entry["files"])
    assert agents.LOCK_FILE in result.written
    assert agents.verify(repo) == []


def test_sync_keeps_vendor_lock_and_hooks(repo: Path) -> None:
    _install(repo, _zip())
    agents.sync(repo)
    assert "impeccable" in agents.read_lock(repo)["vendor"]
    cursor = json.loads((repo / ".cursor/hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert any(MARKER in json.dumps(e) for e in cursor["postToolUse"])
    assert agents.verify(repo) == []


def test_reinstall_is_clean_and_idempotent(repo: Path) -> None:
    _install(repo, _zip())
    _install(repo, _zip())
    cursor = json.loads((repo / ".cursor/hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert sum(MARKER in json.dumps(e) for e in cursor["postToolUse"]) == 1
    assert agents.verify(repo) == []


def test_upgrade_removes_files_dropped_upstream(repo: Path) -> None:
    _install(repo, _zip({".cursor/skills/impeccable/reference/old.md": b"old"}))
    assert (repo / ".cursor/skills/impeccable/reference/old.md").is_file()
    _install(repo, _zip())
    assert not (repo / ".cursor/skills/impeccable/reference/old.md").exists()


@pytest.mark.parametrize(
    ("archive", "message"),
    [
        (_zip({".cursor/skills/impeccable/../../../evil.sh": b"x"}), "escapes"),
        (_zip(symlink=".cursor/skills/impeccable/link"), "symlink"),
    ],
)
def test_unsafe_archives_are_refused(repo: Path, archive: bytes, message: str) -> None:
    with pytest.raises(agents.AgentsError, match=message):
        _install(repo, archive)
    assert not (repo / ".cursor/skills/impeccable").exists()


def test_hash_and_size_mismatch_install_nothing(repo: Path) -> None:
    archive = _zip()
    pin = vendor.resolve_pin("impeccable", catalogue=_catalogue(archive))
    zip_path, lic = _files(repo.parent, archive + b"tampered")
    with pytest.raises(agents.AgentsError, match="size"):
        vendor.install(repo, pin, archive=zip_path, license_file=lic)
    pin = vendor.resolve_pin("impeccable", catalogue=_catalogue(archive, size=False))
    with pytest.raises(agents.AgentsError, match="SHA-256"):
        vendor.install(repo, pin, archive=zip_path, license_file=lic)
    (repo.parent / "LICENSE.upstream").write_bytes(b"different")
    zip_path.write_bytes(archive)
    with pytest.raises(agents.AgentsError, match="LICENSE"):
        vendor.install(repo, pin, archive=zip_path, license_file=lic)
    assert not (repo / ".cursor/skills/impeccable").exists()
    assert "vendor" not in agents.read_lock(repo)


def test_untracked_copy_needs_replace(repo: Path) -> None:
    manual = repo / ".cursor/skills/impeccable/SKILL.md"
    manual.parent.mkdir(parents=True)
    manual.write_text("hand copied", encoding="utf-8")
    with pytest.raises(agents.AgentsError, match="--replace"):
        _install(repo, _zip())
    _install(repo, _zip(), replace_existing=True)
    assert "hand copied" not in manual.read_text(encoding="utf-8")


def test_drift_is_reported_and_blocks_reinstall(repo: Path) -> None:
    _install(repo, _zip())
    (repo / ".cursor/skills/impeccable/SKILL.md").write_text("edited", encoding="utf-8")
    assert any("modified since install (impeccable)" in p for p in agents.verify(repo))
    with pytest.raises(agents.AgentsError, match="edited since install"):
        _install(repo, _zip())


def test_remove_restores_previous_state(repo: Path) -> None:
    _install(repo, _zip())
    vendor.remove(repo, "impeccable")
    assert not (repo / ".cursor/skills/impeccable").exists()
    # The folder is shared with papita's own subagents, which must survive the removal.
    assert not list((repo / ".cursor/agents").glob("impeccable-*"))
    assert (repo / ".cursor/agents/papita-reviewer.md").is_file()
    cursor = json.loads((repo / ".cursor/hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert not any(MARKER in json.dumps(e) for entries in cursor.values() for e in entries)
    assert any(agents.HOOK_SCRIPT in json.dumps(e) for e in cursor["beforeReadFile"])
    assert "vendor" not in agents.read_lock(repo)
    with pytest.raises(agents.AgentsError, match="not installed"):
        vendor.remove(repo, "impeccable")


def test_install_downloads_through_the_fetcher(repo: Path) -> None:
    archive = _zip()
    pin = vendor.resolve_pin("impeccable", catalogue=_catalogue(archive))
    seen: list[str] = []

    def fake_fetch(url: str, out: IO[bytes], limit: int) -> None:
        seen.append(url)
        out.write(archive if url == pin.archive_url else LICENSE_TEXT)

    vendor.install(repo, pin, fetch=fake_fetch)
    assert seen == [pin.archive_url, pin.license_url]
    assert (repo / ".cursor" / MARKER).is_file()


def test_pin_resolution_errors() -> None:
    with pytest.raises(agents.AgentsError, match="unknown vendor pack"):
        vendor.resolve_pin("nope")
    with pytest.raises(agents.AgentsError, match="--sha256"):
        vendor.resolve_pin("impeccable", version="0.0.1")
    custom = vendor.resolve_pin("impeccable", version="0.0.1", sha256="A" * 64)
    assert custom.tag == "skill-v0.0.1" and custom.archive_sha256 == "a" * 64 and custom.archive_size is None


def test_https_fetch_refuses_plain_http() -> None:
    with pytest.raises(agents.AgentsError, match="non-HTTPS"):
        vendor.https_fetch("http://example.com/pack.zip", io.BytesIO(), 10)


def test_cli_rejects_archive_that_does_not_match_standard_pin(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    zip_path, lic = _files(repo.parent, _zip())
    code = main(
        [
            "agents",
            "install",
            "impeccable",
            "--root",
            str(repo),
            "--archive",
            str(zip_path),
            "--license-file",
            str(lic),
        ]
    )
    assert code == 1
    assert "does not match the pinned" in capsys.readouterr().err
    assert main(["agents", "list", "--root", str(repo)]) == 0
    assert "impeccable" in capsys.readouterr().out


# ------------------------------------------------------------------ audit regressions (F1, F13-F15)


def _snapshot(repo: Path) -> dict[str, bytes]:
    return {
        path.relative_to(repo).as_posix(): path.read_bytes()
        for path in sorted(repo.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def _tamper_vendor_lock(repo: Path, **changes: Any) -> None:
    lock_path = repo / agents.LOCK_FILE
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    entry = lock["vendor"]["impeccable"]
    extra_file = changes.pop("extra_file", None)
    if extra_file is not None:
        entry["files"].append(extra_file)
    entry.update(changes)
    lock_path.write_text(json.dumps(lock), encoding="utf-8")


@pytest.mark.parametrize("operation", ["remove-force", "install-replace"])
@pytest.mark.parametrize("case", ["dotdot", "absolute", "unmanaged", "papita-managed"])
def test_vendor_refuses_tampered_lock_paths(
    repo: Path, tmp_path_factory: pytest.TempPathFactory, operation: str, case: str
) -> None:
    archive = _zip()
    _install(repo, archive)
    victim = tmp_path_factory.mktemp("outside") / "victim.txt"
    victim.write_text("precious\n", encoding="utf-8")
    rel = {
        "dotdot": os.path.relpath(victim, repo),
        "absolute": str(victim),
        "unmanaged": "README.md",
        "papita-managed": ".cursor/rules/papita/core/guardrails.mdc",
    }[case]
    if case in {"unmanaged", "papita-managed"}:
        victim = repo / rel
        victim.write_text("precious\n", encoding="utf-8")
    _tamper_vendor_lock(repo, extra_file={"path": rel, "sha256": _sha(b"precious\n")})

    def run() -> object:
        if operation == "remove-force":
            return vendor.remove(repo, "impeccable", force=True)
        return _install(repo, archive, replace_existing=True)

    with pytest.raises(agents.AgentsError, match="refusing"):
        run()
    assert victim.read_text(encoding="utf-8") == "precious\n"
    assert any(agents.LOCK_FILE in problem for problem in agents.verify(repo))


@pytest.mark.parametrize(
    ("replace", "message"),
    [
        ({".cursor/hooks.json": b"{not json"}, "not valid JSON"),
        ({".claude/settings.json": b"[]"}, "must contain a JSON object"),
        ({".claude/settings.json": b'{"hooks": []}'}, "must be a JSON object"),
        ({".cursor/hooks.json": b'{"hooks": {"postToolUse": 3}}'}, "must be a JSON list"),
        ({".claude/settings.json": None}, "archive has no"),
    ],
)
def test_bad_archive_metadata_installs_nothing(
    repo: Path, replace: dict[str, bytes | None], message: str
) -> None:
    before = _snapshot(repo)
    with pytest.raises(agents.AgentsError, match=message):
        _install(repo, _zip(replace=replace))
    assert _snapshot(repo) == before


def test_corrupt_archive_with_matching_hash_installs_nothing(repo: Path) -> None:
    before = _snapshot(repo)
    with pytest.raises(agents.AgentsError, match="cannot install impeccable"):
        _install(repo, b"this is not a zip archive")
    assert _snapshot(repo) == before


def test_existing_hooks_file_with_bad_shape_installs_nothing(repo: Path) -> None:
    (repo / ".claude/settings.json").write_text('{"hooks": {"Stop": "x"}}', encoding="utf-8")
    before = _snapshot(repo)
    with pytest.raises(agents.AgentsError, match="must be a JSON list"):
        _install(repo, _zip())
    assert _snapshot(repo) == before


@pytest.mark.parametrize("marker", ["", "   ", agents.HOOK_SCRIPT, 7])
def test_unusable_hook_marker_is_refused(marker: object) -> None:
    catalogue = _catalogue(_zip())
    catalogue["impeccable"]["hook_marker"] = marker
    with pytest.raises(agents.AgentsError, match="hook_marker"):
        vendor.resolve_pin("impeccable", catalogue=catalogue)


@pytest.mark.parametrize("marker", ["", "papita", "python3", agents.HOOK_SCRIPT])
def test_remove_ignores_tampered_lock_marker_and_keeps_papita_hooks(repo: Path, marker: str) -> None:
    _install(repo, _zip())
    _tamper_vendor_lock(repo, hook_marker=marker)
    vendor.remove(repo, "impeccable")
    for target in (".cursor/hooks.json", ".claude/settings.json"):
        text = (repo / target).read_text(encoding="utf-8")
        assert agents.HOOK_SCRIPT in text and MARKER not in text
    assert agents.verify(repo) == []


def test_remove_strips_only_vendor_hooks_inside_shared_claude_groups(repo: Path) -> None:
    ours = agents.claude_hooks()["SessionStart"][0]["hooks"][0]
    theirs = {"type": "command", "command": _hook_cmd("${CLAUDE_PROJECT_DIR}/.claude")}
    settings_path = repo / ".claude/settings.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    settings["hooks"]["Stop"] = [{"hooks": [ours, theirs]}]
    settings_path.write_text(json.dumps(settings), encoding="utf-8")
    _install(repo, _zip())
    vendor.remove(repo, "impeccable")
    stop = json.loads(settings_path.read_text(encoding="utf-8"))["hooks"]["Stop"]
    assert stop == [{"hooks": [ours]}]


def test_untracked_subagent_file_needs_replace(repo: Path) -> None:
    manual = repo / ".cursor/agents/impeccable-documenter.md"
    manual.parent.mkdir(parents=True, exist_ok=True)
    manual.write_text("hand written", encoding="utf-8")
    with pytest.raises(agents.AgentsError, match="--replace"):
        _install(repo, _zip())
    assert manual.read_text(encoding="utf-8") == "hand written"
    assert not (repo / ".cursor/skills/impeccable").exists()


@pytest.mark.parametrize(
    "rel", [".cursor/skills/impeccable/SKILL.md", ".cursor/agents/impeccable-documenter.md"]
)
@pytest.mark.parametrize("replace_existing", [False, True])
def test_symlinked_destination_is_refused(
    repo: Path, tmp_path_factory: pytest.TempPathFactory, rel: str, replace_existing: bool
) -> None:
    outside = tmp_path_factory.mktemp("outside") / "target.md"
    outside.write_text("precious\n", encoding="utf-8")
    link = repo / rel
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside)
    with pytest.raises(agents.AgentsError, match="symlink"):
        _install(repo, _zip(), replace_existing=replace_existing)
    assert outside.read_text(encoding="utf-8") == "precious\n"


@pytest.mark.parametrize("rel", [".cursor/skills/impeccable", ".cursor/agents"])
def test_symlinked_destination_directory_is_refused(
    repo: Path, tmp_path_factory: pytest.TempPathFactory, rel: str
) -> None:
    outside = tmp_path_factory.mktemp("outside")
    if (repo / rel).is_dir():
        # ``init`` already created the folder; replace it with the symlink under test.
        shutil.rmtree(repo / rel)
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).symlink_to(outside, target_is_directory=True)
    with pytest.raises(agents.AgentsError, match=r"symlink|refusing"):
        _install(repo, _zip(), replace_existing=True)
    assert list(outside.iterdir()) == []


def test_symlinked_hooks_target_is_refused(repo: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    settings = repo / ".claude/settings.json"
    outside = tmp_path_factory.mktemp("outside") / "settings.json"
    outside.write_bytes(settings.read_bytes())
    settings.unlink()
    settings.symlink_to(outside)
    before = outside.read_bytes()
    with pytest.raises(agents.AgentsError, match="symlink"):
        _install(repo, _zip())
    assert outside.read_bytes() == before
    assert not (repo / ".cursor/skills/impeccable").exists()
