"""``papita agents``: install the framework's rules, guides, skills and hooks into a repo.

The agent pack ships inside the package (``papita.agent_pack``). ``sync`` renders the parts a
repo needs, by detection or by ``.papita/project.toml``, into each enabled harness, records a
hash for every managed file in ``agents.lock.json``, and ``verify`` reports drift. Stdlib only.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import subprocess
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any

from papita import __version__

PROJECT_FILE = ".papita/project.toml"
LOCK_FILE = "agents.lock.json"
HARNESSES = ("cursor", "claude", "codex")
HOOK_SCRIPT = ".cursor/hooks/papita_hooks.py"
_HOOK_MARK = "papita_hooks.py"
_PY_IMPORT = re.compile(r"^\s*(?:from|import)\s+papita\.([a-z_]+)", re.MULTILINE)
_SKIP_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "dist", "build", ".tmp", "__pycache__"})

PROJECT_TEMPLATE = """\
# Papita project settings (project-owned; commit this file).

[agents]
# Harnesses to render for: "cursor", "claude", "codex".
harnesses = ["cursor", "claude"]
# "auto" detects framework components from imports, package.json and charts.
components = "auto"
extra_components = []
exclude_components = []
# "auto" detects stack packs (python, migrations, testing, helm, web-next, web-vite).
stack = "auto"

[agents.mcp]
# Read-only MCP tools to allow without asking, as glob patterns (others ask a human).
allow_tools = []

[issues]
# Used by the create-issue and plan-issue skills.
prefix = "APP"
domains = ["api", "web", "infra", "docs"]
"""


class AgentsError(ValueError):
    """Raised for invalid agent configuration or an unsafe sync."""


@dataclass(frozen=True, slots=True)
class Selection:
    """What a repo gets: harnesses, stack packs and framework components."""

    harnesses: tuple[str, ...]
    stack: tuple[str, ...]
    components: tuple[str, ...]


@dataclass(slots=True)
class SyncResult:
    """Files written, removed and left alone by ``sync``."""

    written: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def pack_root() -> Traversable:
    """The packaged agent pack."""
    return files("papita.agent_pack")


def load_manifest() -> dict[str, Any]:
    """Parse the pack catalogue."""
    return tomllib.loads(pack_root().joinpath("manifest.toml").read_text(encoding="utf-8"))


def load_project(root: Path) -> dict[str, Any]:
    """Parse ``.papita/project.toml`` (empty when absent)."""
    path = root / PROJECT_FILE
    if not path.is_file():
        return {}
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise AgentsError(f"{PROJECT_FILE} is not valid TOML: {exc}") from exc


# ------------------------------------------------------------------------------- detection


def _repo_files(root: Path) -> list[str]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],  # noqa: S607
            cwd=root,
            check=True,
            capture_output=True,
        ).stdout
        return sorted(rel for rel in out.decode().split("\0") if rel)
    except (OSError, subprocess.CalledProcessError):
        found = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
            for name in filenames:
                found.append(Path(dirpath, name).relative_to(root).as_posix())
        return sorted(found)


def _read(root: Path, rel: str) -> str:
    try:
        return (root / rel).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _node_dependencies(root: Path, rels: Iterable[str]) -> set[str]:
    deps: set[str] = set()
    for rel in rels:
        if Path(rel).name != "package.json" or "node_modules/" in rel:
            continue
        try:
            data = json.loads(_read(root, rel))
        except ValueError:
            continue
        for key in ("dependencies", "devDependencies", "peerDependencies"):
            section = data.get(key) if isinstance(data, dict) else None
            if isinstance(section, dict):
                deps.update(section)
    return deps


def detect(root: Path, manifest: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """Detect stack packs and components used by the repo at ``root``."""
    rels = _repo_files(root)
    names = {Path(rel).name for rel in rels}
    node_deps = _node_dependencies(root, rels)
    py_modules: set[str] = set()
    for rel in rels:
        if rel.endswith(".py"):
            py_modules.update(_PY_IMPORT.findall(_read(root, rel)))

    stack = []
    for name, spec in manifest.get("stack", {}).items():
        if (
            spec.get("always")
            or any(Path(d).name in names or d in rels for d in spec.get("detect", []))
            or spec.get("node_dependency") in node_deps
        ):
            stack.append(name)

    components = []
    for name, spec in manifest.get("components", {}).items():
        node_packages = spec.get("node_package", [])
        node_packages = [node_packages] if isinstance(node_packages, str) else node_packages
        hit = bool(spec.get("always")) or spec.get("python_module") in py_modules
        hit = hit or any(pkg in node_deps for pkg in node_packages)
        hit = hit or any(f in rels or (root / f).exists() for f in spec.get("files", []))
        for rule in spec.get("file_contains", []):
            glob, _, needle = rule.partition(":")
            if any(fnmatch.fnmatchcase(rel, glob) and needle in _read(root, rel) for rel in rels):
                hit = True
                break
        if hit:
            components.append(name)
    return stack, components


def _as_list(value: Any, what: str) -> list[str]:
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return list(value)
    raise AgentsError(f'[agents].{what} must be "auto" or a list of strings')


def select(root: Path, manifest: Mapping[str, Any], project: Mapping[str, Any]) -> Selection:
    """Resolve the selection from ``[agents]`` settings plus detection."""
    agents = project.get("agents", {})
    harnesses = _as_list(agents.get("harnesses", ["cursor"]), "harnesses")
    unknown = sorted(set(harnesses) - set(HARNESSES))
    if unknown:
        raise AgentsError(f"unknown harness(es): {', '.join(unknown)}")
    detected_stack, detected_components = detect(root, manifest)
    stack_cfg = agents.get("stack", "auto")
    stack = detected_stack if stack_cfg == "auto" else _as_list(stack_cfg, "stack")
    comp_cfg = agents.get("components", "auto")
    components = detected_components if comp_cfg == "auto" else _as_list(comp_cfg, "components")
    components += _as_list(agents.get("extra_components", []), "extra_components")
    excluded = set(_as_list(agents.get("exclude_components", []), "exclude_components"))
    always = [n for n, spec in manifest["components"].items() if spec.get("always")]
    components = [c for c in dict.fromkeys([*always, *components]) if c not in excluded or c in always]
    for kind, chosen in (("stack", stack), ("components", components)):
        bad = sorted(set(chosen) - set(manifest[kind]))
        if bad:
            raise AgentsError(f"unknown {kind}: {', '.join(bad)}")
    order = list(manifest["components"])
    return Selection(
        tuple(harnesses),
        tuple(s for s in manifest["stack"] if s in stack),
        tuple(sorted(components, key=order.index)),
    )


# ------------------------------------------------------------------------------- rendering


def _walk(node: Traversable, prefix: str = "") -> Iterable[tuple[str, Traversable]]:
    for child in sorted(node.iterdir(), key=lambda item: item.name):
        rel = f"{prefix}{child.name}"
        if child.is_dir():
            yield from _walk(child, f"{rel}/")
        elif child.name != "__init__.py" and not child.name.endswith((".pyc", ".DS_Store")):
            yield rel, child


def selected_skills(manifest: Mapping[str, Any], selection: Selection) -> list[str]:
    """Core skills plus the skills that enabled components bring."""
    extra = [s for c in selection.components for s in manifest["components"][c].get("skills", [])]
    return list(dict.fromkeys([*manifest["core"]["skills"], *extra]))


def _component_index(manifest: Mapping[str, Any], components: Sequence[str]) -> str:
    rows = ["| Component | What it gives you | Guide |", "|---|---|---|"]
    for name in components:
        spec = manifest["components"][name]
        rows.append(
            f"| `{spec['title']}` | {spec['summary']} | [references/{name}.md](references/{name}.md) |"
        )
    return "\n".join(rows)


def render_files(manifest: Mapping[str, Any], selection: Selection) -> dict[str, bytes]:
    """Managed files (path relative to the repo root → content) for the selection."""
    pack = pack_root()
    out: dict[str, bytes] = {}
    rules = pack.joinpath("rules")
    for name in manifest["core"]["rules"]:
        out[f".cursor/rules/papita/core/{name}.mdc"] = rules.joinpath("core", f"{name}.mdc").read_bytes()
    for name in selection.stack:
        out[f".cursor/rules/papita/stack/{name}.mdc"] = rules.joinpath("stack", f"{name}.mdc").read_bytes()
    for name in selection.components:
        rule = rules.joinpath("components", f"{name}.mdc")
        if rule.is_file():
            out[f".cursor/rules/papita/components/{name}.mdc"] = rule.read_bytes()
    skills = pack.joinpath("skills")
    for skill in selected_skills(manifest, selection):
        for rel, item in _walk(skills.joinpath(skill)):
            is_reference = skill == "papita-framework" and rel.startswith("references/")
            if is_reference and Path(rel).stem not in selection.components:
                continue
            data = item.read_bytes()
            if skill == "papita-framework" and rel == "SKILL.md":
                index = _component_index(manifest, selection.components)
                data = data.decode().replace("{{component_index}}", index).encode()
            out[f".cursor/skills/{skill}/{rel}"] = data
    out[HOOK_SCRIPT] = pack.joinpath("hooks", "papita_hooks.py").read_bytes()
    out[".cursor/CLAUDE.md"] = _claude_adapter(manifest, selection).encode()
    return out


def _claude_adapter(manifest: Mapping[str, Any], selection: Selection) -> str:
    lines = [
        "<!-- managed by `papita agents sync`; edit .cursor/AGENTS.md and .papita/project.toml instead -->",
        "",
        "# Agent instructions",
        "",
        "@AGENTS.md",
        "",
        "## Framework rules (always apply)",
        "",
        *(f"@rules/papita/core/{name}.mdc" for name in manifest["core"]["rules"]),
        "",
        "## Stack and component rules",
        "",
        "Read the matching file before editing code in that area:",
        "",
        *(f"- `.cursor/rules/papita/stack/{name}.mdc`" for name in selection.stack),
        *(f"- `.cursor/rules/papita/components/{name}.mdc`" for name in selection.components),
        "",
        "Component guides: `.cursor/skills/papita-framework/SKILL.md`.",
        "",
    ]
    return "\n".join(lines)


def _hook(check: str, harness: str, **extra: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {"command": f"python3 {HOOK_SCRIPT} {check} --harness {harness}", **extra}
    return entry


def cursor_hooks() -> dict[str, list[dict[str, Any]]]:
    """Cursor ``hooks.json`` entries owned by the framework."""
    return {
        "sessionStart": [_hook("session-start", "cursor", timeout=10)],
        "beforeReadFile": [_hook("read-guard", "cursor", timeout=5, failClosed=True)],
        "beforeShellExecution": [_hook("shell-gate", "cursor", timeout=5, failClosed=True)],
        "beforeMCPExecution": [_hook("mcp-gate", "cursor", timeout=5, failClosed=True)],
        "postToolUse": [_hook("post-edit", "cursor", timeout=10, matcher="Write|Edit|StrReplace|MultiEdit")],
    }


def claude_hooks() -> dict[str, list[dict[str, Any]]]:
    """Claude Code ``settings.json`` hook groups owned by the framework."""

    def group(matcher: str | None, check: str, timeout: int) -> dict[str, Any]:
        body: dict[str, Any] = {"hooks": [{"type": "command", **_hook(check, "claude", timeout=timeout)}]}
        if matcher:
            body["matcher"] = matcher
        return body

    return {
        "SessionStart": [group(None, "session-start", 10)],
        "PreToolUse": [
            group("Read", "read-guard", 5),
            group("Bash", "shell-gate", 5),
            group("mcp__.*", "mcp-gate", 5),
        ],
        "PostToolUse": [group("Write|Edit|MultiEdit", "post-edit", 10)],
    }


def _is_ours(entry: Any) -> bool:
    return _HOOK_MARK in json.dumps(entry)


def merge_hooks(existing: Mapping[str, Any], ours: Mapping[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """Replace the framework's hook entries and keep everyone else's, per event."""
    merged: dict[str, Any] = {}
    for event, entries in existing.items():
        kept = [entry for entry in entries if not _is_ours(entry)] if isinstance(entries, list) else entries
        if kept:
            merged[event] = kept
    for event, entries in ours.items():
        merged[event] = [*entries, *merged.get(event, [])]
    return merged


def _load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise AgentsError(f"{path.name} is not valid JSON; fix it before syncing") from exc
    if not isinstance(data, dict):
        raise AgentsError(f"{path.name} must contain a JSON object")
    return data


def _dump(data: Any) -> str:
    return json.dumps(data, indent=2, sort_keys=False) + "\n"


# ----------------------------------------------------------------------------------- sync


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def lock_files(value: Any) -> dict[str, str]:
    """Managed-file digests from a lock entry (list of ``{path, sha256}``; legacy mapping accepted)."""
    if isinstance(value, dict):
        return {str(k): str(v) for k, v in value.items()}
    if isinstance(value, list):
        return {str(item["path"]): str(item["sha256"]) for item in value if isinstance(item, dict)}
    return {}


def files_for_lock(files: Mapping[str, str]) -> list[dict[str, str]]:
    """Serialize digests with path and hash on separate lines (keeps secret scanners quiet)."""
    return [{"path": rel, "sha256": digest} for rel, digest in sorted(files.items())]


def read_lock(root: Path) -> dict[str, Any]:
    """Parse ``agents.lock.json`` (empty when absent)."""
    return _load_json(root / LOCK_FILE)


def _symlink(root: Path, link: str, target: str, result: SyncResult) -> None:
    path = root / link
    if path.is_symlink():
        if os.readlink(path) == target:
            return
        path.unlink()
    elif path.exists():
        result.notes.append(f"{link} exists and is not a symlink; left untouched")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(target)
    result.written.append(f"{link} -> {target}")


def _apply_files(
    root: Path,
    planned: Mapping[str, bytes],
    previous: Mapping[str, str],
    result: SyncResult,
    *,
    dry_run: bool,
) -> None:
    for rel in sorted(set(previous) - set(planned)):
        path = root / rel
        if not path.is_file():
            continue
        if _sha(path.read_bytes()) == previous[rel]:
            result.removed.append(rel)
            if not dry_run:
                path.unlink()
        else:
            result.kept.append(rel)
            result.notes.append(f"{rel} is no longer managed but was edited; left in place")
    for rel, data in planned.items():
        path = root / rel
        current = path.read_bytes() if path.is_file() else None
        if current == data:
            continue
        if current is not None and rel in previous and _sha(current) != previous[rel]:
            result.notes.append(f"{rel} had local edits; overwritten (move project rules to rules/project/)")
        result.written.append(rel)
        if not dry_run:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            if rel == HOOK_SCRIPT:
                path.chmod(0o755)


def _apply_harnesses(
    root: Path, manifest: Mapping[str, Any], selection: Selection, result: SyncResult
) -> None:
    if "cursor" in selection.harnesses:
        hooks_path = root / ".cursor/hooks.json"
        existing = _load_json(hooks_path)
        merged = {"version": 1, **existing, "hooks": merge_hooks(existing.get("hooks", {}), cursor_hooks())}
        _write_if_changed(hooks_path, _dump(merged), result, root)
    if "claude" in selection.harnesses:
        settings_path = root / ".claude/settings.json"
        existing = _load_json(settings_path)
        merged = {**existing, "hooks": merge_hooks(existing.get("hooks", {}), claude_hooks())}
        _write_if_changed(settings_path, _dump(merged), result, root)
        for skill in selected_skills(manifest, selection):
            _symlink(root, f".claude/skills/{skill}", f"../../.cursor/skills/{skill}", result)
        _ensure_import(root / "CLAUDE.md", "@.cursor/CLAUDE.md", result, root)
    if "codex" in selection.harnesses:
        _symlink(root, "AGENTS.md", ".cursor/AGENTS.md", result)


def sync(root: Path, *, dry_run: bool = False) -> SyncResult:
    """Render the agent pack into ``root`` and update the lock."""
    manifest = load_manifest()
    selection = select(root, manifest, load_project(root))
    planned = render_files(manifest, selection)
    result = SyncResult()
    _apply_files(root, planned, lock_files(read_lock(root).get("files")), result, dry_run=dry_run)
    if dry_run:
        return result
    _apply_harnesses(root, manifest, selection, result)
    lock = {
        "schema": 1,
        "papita_version": __version__,
        "harnesses": list(selection.harnesses),
        "stack": list(selection.stack),
        "components": list(selection.components),
        "files": files_for_lock({rel: _sha(data) for rel, data in planned.items()}),
    }
    vendor = read_lock(root).get("vendor")
    if vendor:
        lock["vendor"] = vendor
    _write_if_changed(root / LOCK_FILE, _dump(lock), result, root)
    return result


def _write_if_changed(path: Path, text: str, result: SyncResult, root: Path) -> None:
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    result.written.append(path.relative_to(root).as_posix())


def _ensure_import(path: Path, line: str, result: SyncResult, root: Path) -> None:
    rel = path.relative_to(root).as_posix()
    if not path.exists():
        path.write_text(f"{line}\n", encoding="utf-8")
        result.written.append(rel)
    elif line not in path.read_text(encoding="utf-8"):
        result.notes.append(f"{rel} exists; add the line '{line}' so Claude Code loads the framework rules")


def init(root: Path) -> SyncResult:
    """Create the project-owned files if missing, then sync."""
    created = []
    project = root / PROJECT_FILE
    if not project.exists():
        project.parent.mkdir(parents=True, exist_ok=True)
        project.write_text(PROJECT_TEMPLATE, encoding="utf-8")
        created.append(PROJECT_FILE)
    agents_md = root / ".cursor/AGENTS.md"
    if not agents_md.exists():
        agents_md.parent.mkdir(parents=True, exist_ok=True)
        agents_md.write_bytes(pack_root().joinpath("templates", "AGENTS.md").read_bytes())
        created.append(".cursor/AGENTS.md")
    result = sync(root)
    result.written[:0] = created
    return result


# --------------------------------------------------------------------------------- verify


def verify(root: Path) -> list[str]:
    """Problems with the installed pack: drift, missing hooks, stale version."""
    lock = read_lock(root)
    if not lock:
        return [f"{LOCK_FILE} not found; run `papita agents init`"]
    problems = []
    for rel, digest in sorted(lock_files(lock.get("files")).items()):
        path = root / rel
        if not path.is_file():
            problems.append(f"{rel}: missing")
        elif _sha(path.read_bytes()) != digest:
            problems.append(f"{rel}: modified since the last sync")
    harnesses = lock.get("harnesses", [])
    checks = (("cursor", ".cursor/hooks.json"), ("claude", ".claude/settings.json"))
    for harness, rel in checks:
        if harness in harnesses:
            hooks = _load_json(root / rel).get("hooks", {})
            if not any(_is_ours(entry) for entries in hooks.values() for entry in entries):
                problems.append(f"{rel}: framework hooks are missing")
    from papita.cli.vendor import verify_vendor  # noqa: PLC0415 - vendor imports this module

    problems.extend(verify_vendor(root))
    if lock.get("papita_version") != __version__:
        problems.append(
            f"{LOCK_FILE}: synced with papita {lock.get('papita_version')}, installed {__version__}; "
            "run `papita agents sync`"
        )
    return problems


def describe(root: Path) -> list[str]:
    """Human-readable summary of what ``sync`` would install."""
    manifest = load_manifest()
    selection = select(root, manifest, load_project(root))
    lines = [f"harnesses: {', '.join(selection.harnesses)}", f"stack: {', '.join(selection.stack) or '-'}"]
    lines.append("components:")
    for name, spec in manifest["components"].items():
        mark = "x" if name in selection.components else " "
        lines.append(f"  [{mark}] {name:<10} {spec['summary']}")
    return lines
