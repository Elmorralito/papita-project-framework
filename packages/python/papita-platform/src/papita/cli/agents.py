"""``papita agents``: install the framework's rules, guides, skills and hooks into a repo.

The agent pack ships inside the package (``papita.agent_pack``). ``sync`` renders the parts a
repo needs, by detection or by ``.papita/project.toml``, into each enabled harness, records a
hash for every managed file in ``agents.lock.json``, and ``verify`` reports drift. Stdlib only.
"""

from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import tomllib
from collections.abc import Callable, Iterable, Mapping, Sequence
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
CLAUDE_ADAPTER = ".cursor/CLAUDE.md"
CLAUDE_SKILLS = ".claude/skills"
# Subagent folders per harness (Codex has none). Files are named ``papita-*`` so they never clash
# with a vendor pack's subagents, such as the ``impeccable-*`` ones.
SUBAGENT_DIRS = {"cursor": ".cursor/agents", "claude": ".claude/agents"}
SUBAGENT_PREFIX = "papita-"
# Subagents may only read and search: the catalogue cannot grant edit or shell tools.
SUBAGENT_TOOLS = frozenset({"Read", "Grep", "Glob"})
MCP_TEMPLATE_DIR = ".papita/templates/mcp/"
_HOOK_MARK = "papita_hooks.py"
_PY_IMPORT = re.compile(r"^\s*(?:from|import)\s+papita\.([a-z_]+)", re.MULTILINE)
_PY_FROM_IMPORT = re.compile(r"^\s*from\s+papita\s+import\s+(\([^)]*\)|[^\n#]*)", re.MULTILINE)
_PY_PLAIN_IMPORT = re.compile(r"^\s*import\s+([^\n#]+)", re.MULTILINE)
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


def python_modules(text: str) -> set[str]:
    """Framework modules imported by Python source (``import papita.x``, ``from papita import x, y``)."""
    found = set(_PY_IMPORT.findall(text))
    for group in _PY_FROM_IMPORT.findall(text):
        for item in group.strip().strip("()").replace("\\\n", " ").split(","):
            words = item.split()
            if words and re.fullmatch(r"[a-z_]+", words[0]):
                found.add(words[0])
    for group in _PY_PLAIN_IMPORT.findall(text):
        for item in group.split(","):
            match = re.match(r"\s*papita\.([a-z_]+)", item)
            if match:
                found.add(match.group(1))
    return found


def _path_detected(pattern: str, rels: Sequence[str], rel_set: set[str]) -> bool:
    """``pattern`` is an exact repo-relative path or a glob such as ``*/alembic/env.py``."""
    if any(char in pattern for char in "*?["):
        return any(fnmatch.fnmatchcase(rel, pattern) for rel in rels)
    return pattern in rel_set


def detect(root: Path, manifest: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """Detect stack packs and components used by the repo at ``root``."""
    rels = _repo_files(root)
    rel_set = set(rels)
    node_deps = _node_dependencies(root, rels)
    py_modules: set[str] = set()
    for rel in rels:
        if rel.endswith(".py"):
            py_modules.update(python_modules(_read(root, rel)))

    stack = []
    for name, spec in manifest.get("stack", {}).items():
        if (
            spec.get("always")
            or any(_path_detected(d, rels, rel_set) for d in spec.get("detect", []))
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
    if not isinstance(agents, dict):
        raise AgentsError(f"[agents] in {PROJECT_FILE} must be a table")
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


def _subagent_spec(manifest: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    """The catalogue entry of a subagent, refused unless it is described and read-only."""
    spec = manifest.get("subagents", {}).get(name)
    if not isinstance(spec, dict) or not isinstance(spec.get("description"), str) or not spec["description"]:
        raise AgentsError(f"subagent {name} needs a description in the manifest")
    tools = spec.get("tools")
    allowed = isinstance(tools, list) and all(
        isinstance(tool, str) and tool in SUBAGENT_TOOLS for tool in tools
    )
    if not allowed:
        raise AgentsError(f"subagent {name} may only use the tools {sorted(SUBAGENT_TOOLS)}")
    return spec


def _subagent_file(name: str, spec: Mapping[str, Any], body: str, harness: str) -> str:
    """One subagent file: harness frontmatter from the catalogue, then the pack's body."""
    head = [
        "---",
        f"name: {name}",
        f"description: {json.dumps(spec['description'])}",
        "model: inherit",
    ]
    if harness == "cursor":
        head += ["readonly: true", "is_background: false"]
    else:
        head.append(f"tools: {', '.join(spec['tools'])}")
    head += ["---", "", "<!-- managed by `papita agents sync`; change the pack, not this file -->", ""]
    return "\n".join(head) + "\n" + body.rstrip() + "\n"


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
    for name in manifest["core"].get("subagents", []):
        spec = _subagent_spec(manifest, name)
        body = pack.joinpath("agents", f"{name}.md").read_text(encoding="utf-8")
        for harness, folder in SUBAGENT_DIRS.items():
            if harness in selection.harnesses:
                out[f"{folder}/{name}.md"] = _subagent_file(name, spec, body, harness).encode()
    if "mcp" in selection.components:
        template = pack.joinpath("templates", "mcp", "server.template.json")
        out[f"{MCP_TEMPLATE_DIR}server.template.json"] = template.read_bytes()
    out[HOOK_SCRIPT] = pack.joinpath("hooks", "papita_hooks.py").read_bytes()
    out[CLAUDE_ADAPTER] = _claude_adapter(manifest, selection).encode()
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
    if harness == "claude":
        # Claude Code may run hooks from a subdirectory; Cursor runs project hooks from the root.
        project = '"$CLAUDE_PROJECT_DIR"'
        command = f"python3 {project}/{HOOK_SCRIPT} {check} --harness claude --root {project}"
    else:
        command = f"python3 {HOOK_SCRIPT} {check} --harness {harness}"
    return {"command": command, **extra}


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
            group("Read|Grep|Glob|NotebookRead", "read-guard", 5),
            group("Bash", "shell-gate", 5),
            group("mcp__.*", "mcp-gate", 5),
        ],
        "PostToolUse": [group("Write|Edit|MultiEdit|NotebookEdit", "post-edit", 10)],
    }


def _is_ours(entry: Any) -> bool:
    return _HOOK_MARK in json.dumps(entry)


def hook_section(data: Mapping[str, Any], name: str) -> dict[str, list[Any]]:
    """The ``hooks`` object of a hooks/settings file, checked to map each event to a list."""
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict):
        raise AgentsError(f"{name}: 'hooks' must be a JSON object")
    for event, entries in hooks.items():
        if not isinstance(entries, list):
            raise AgentsError(f"{name}: hooks.{event} must be a JSON list")
    return hooks


def filter_hook_entries(entries: Iterable[Any], drop: Callable[[Any], bool]) -> list[Any]:
    """Drop matching hooks; Claude groups are filtered per inner hook and kept while non-empty."""
    kept = []
    for entry in entries:
        inner = entry.get("hooks") if isinstance(entry, dict) else None
        if isinstance(inner, list):
            remaining = [hook for hook in inner if not drop(hook)]
            if remaining:
                kept.append(entry if len(remaining) == len(inner) else {**entry, "hooks": remaining})
        elif not drop(entry):
            kept.append(entry)
    return kept


def merge_hooks(existing: Mapping[str, Any], ours: Mapping[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """Replace the framework's hook entries and keep everyone else's, per event."""
    merged: dict[str, Any] = {}
    for event, entries in existing.items():
        if not isinstance(entries, list):
            raise AgentsError(f"hooks.{event} must be a JSON list")
        kept = filter_hook_entries(entries, _is_ours)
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
        return {
            item["path"]: item["sha256"]
            for item in value
            if isinstance(item, dict)
            and isinstance(item.get("path"), str)
            and isinstance(item.get("sha256"), str)
        }
    return {}


def files_for_lock(files: Mapping[str, str]) -> list[dict[str, str]]:
    """Serialize digests with path and hash on separate lines (keeps secret scanners quiet)."""
    return [{"path": rel, "sha256": digest} for rel, digest in sorted(files.items())]


def read_lock(root: Path) -> dict[str, Any]:
    """Parse ``agents.lock.json`` (empty when absent)."""
    return _load_json(root / LOCK_FILE)


def retired_skills(manifest: Mapping[str, Any] | None = None) -> list[str]:
    """Skills earlier releases shipped (``[core].retired_skills``); sync may still clean them up."""
    retired = (load_manifest() if manifest is None else manifest).get("core", {}).get("retired_skills", [])
    if not isinstance(retired, list) or not all(
        isinstance(skill, str) and re.fullmatch(r"\w[\w.-]*", skill) for skill in retired
    ):
        raise AgentsError("manifest [core].retired_skills must be a list of skill names")
    return list(retired)


def managed_prefixes() -> tuple[str, ...]:
    """Directory prefixes the framework may write or delete under (rules, current and retired skills)."""
    skills = {item.name for item in pack_root().joinpath("skills").iterdir() if item.is_dir()}
    skills.update(retired_skills())
    subagent_prefixes = tuple(f"{folder}/{SUBAGENT_PREFIX}" for folder in SUBAGENT_DIRS.values())
    return (
        ".cursor/rules/papita/",
        *subagent_prefixes,
        MCP_TEMPLATE_DIR,
        *(f".cursor/skills/{skill}/" for skill in sorted(skills)),
    )


MANAGED_FILES = (HOOK_SCRIPT, CLAUDE_ADAPTER)


def check_rel_path(root: Path, rel: Any, prefixes: Sequence[str], exact: Sequence[str] = ()) -> str:
    """Return ``rel`` if it is a safe repo-relative path under ``prefixes`` (or in ``exact``)."""
    if not isinstance(rel, str) or not rel:
        raise AgentsError(f"refusing invalid managed path {rel!r}")
    parts = rel.split("/")
    if "\\" in rel or rel.startswith("/") or re.match(r"[A-Za-z]:", rel) or {"", ".", ".."} & set(parts):
        raise AgentsError(f"refusing unsafe managed path {rel!r}")
    if rel not in exact and not rel.startswith(tuple(prefixes)):
        raise AgentsError(f"refusing {rel!r}: it is outside the paths papita manages")
    try:
        (root / rel).parent.resolve().relative_to(root.resolve())
    except ValueError as exc:
        raise AgentsError(f"refusing {rel!r}: it resolves outside the repository") from exc
    return rel


def check_no_symlinked_parent(root: Path, rel: str) -> None:
    """Refuse ``rel`` when any directory between ``root`` and it is a symlink."""
    current = root
    for part in rel.split("/")[:-1]:
        current = current / part
        if current.is_symlink():
            raise AgentsError(f"refusing to touch {rel}: {current.relative_to(root).as_posix()} is a symlink")


def _new_file_mode() -> int:
    mask = os.umask(0)
    os.umask(mask)
    return 0o666 & ~mask


def safe_write(
    root: Path, rel: str, data: bytes, *, mode: int | None = None, replace_symlink: bool = False
) -> None:
    """Write ``root/rel`` atomically (temp file + ``os.replace``) without following symlinks."""
    check_no_symlinked_parent(root, rel)
    path = root / rel
    if path.is_symlink() and not replace_symlink:
        raise AgentsError(f"refusing to write {rel}: it is a symlink")
    if mode is None:
        mode = (
            stat.S_IMODE(path.lstat().st_mode)
            if path.is_file() and not path.is_symlink()
            else _new_file_mode()
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            os.fchmod(handle.fileno(), mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _symlink(
    root: Path, link: str, target: str, result: SyncResult, *, adopt: bool, skipped: set[str]
) -> None:
    """Point ``link`` at ``target``; a foreign symlink there is kept as unadopted unless ``adopt``."""
    check_no_symlinked_parent(root, link)
    path = root / link
    if path.is_symlink():
        current = os.readlink(path)
        if current == target:
            return
        if not adopt:
            skipped.add(link)
            result.kept.append(link)
            result.notes.append(
                f"{link} is a symlink to {current} that papita did not create; left untouched "
                "(sync with adopt to point it at the framework copy)"
            )
            return
        path.unlink()
        result.notes.append(f"{link} pointed at {current}; adopted and relinked")
    elif path.exists():
        skipped.add(link)
        result.kept.append(link)
        result.notes.append(f"{link} exists and is not a symlink; left untouched (move it away to link it)")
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
    adopt: bool,
) -> set[str]:
    """Write planned files and remove stale ones; return project files left alone at managed paths."""
    prefixes = managed_prefixes()
    for rel in sorted({*previous, *planned}):
        check_rel_path(root, rel, prefixes, MANAGED_FILES)
        check_no_symlinked_parent(root, rel)
    for rel in sorted(set(previous) - set(planned)):
        path = root / rel
        if path.is_symlink() or not path.is_file():
            continue
        if _sha(path.read_bytes()) == previous[rel]:
            result.removed.append(rel)
            if not dry_run:
                path.unlink()
        else:
            result.kept.append(rel)
            result.notes.append(f"{rel} is no longer managed but was edited; left in place")
    skipped: set[str] = set()
    for rel, data in planned.items():
        path = root / rel
        exists = os.path.lexists(path)
        current = path.read_bytes() if exists and path.is_file() and not path.is_symlink() else None
        if current == data:
            continue
        if exists and rel not in previous:
            if not adopt:
                skipped.add(rel)
                result.kept.append(rel)
                result.notes.append(
                    f"{rel} already exists and was not installed by papita; left untouched "
                    "(sync with adopt to replace it with the framework copy)"
                )
                continue
            result.notes.append(f"{rel} was not installed by papita; adopted and overwritten")
        elif exists and (current is None or _sha(current) != previous[rel]):
            result.notes.append(f"{rel} had local edits; overwritten (move project rules to rules/project/)")
        result.written.append(rel)
        if not dry_run:
            safe_write(root, rel, data, mode=0o755 if rel == HOOK_SCRIPT else None, replace_symlink=True)
    return skipped


def _check_json_target(root: Path, rel: str) -> None:
    check_no_symlinked_parent(root, rel)
    if (root / rel).is_symlink():
        raise AgentsError(f"refusing to write {rel}: it is a symlink")


def _plan_harnesses(root: Path, selection: Selection) -> dict[str, str]:
    """Merged hooks/settings JSON per enabled harness, validated before any file is written."""
    planned: dict[str, str] = {}
    targets = (
        ("cursor", ".cursor/hooks.json", cursor_hooks()),
        ("claude", ".claude/settings.json", claude_hooks()),
    )
    for harness, rel, ours in targets:
        if harness not in selection.harnesses:
            continue
        _check_json_target(root, rel)
        existing = _load_json(root / rel)
        header = {"version": 1} if harness == "cursor" else {}
        planned[rel] = _dump({**header, **existing, "hooks": merge_hooks(hook_section(existing, rel), ours)})
    return planned


def _check_hook_script(
    root: Path, data: bytes, previous: Mapping[str, str], selection: Selection, *, adopt: bool
) -> None:
    """Refuse to wire the hooks to a script at ``HOOK_SCRIPT`` that papita did not install."""
    if adopt or HOOK_SCRIPT in previous or not {"cursor", "claude"} & set(selection.harnesses):
        return
    path = root / HOOK_SCRIPT
    if not os.path.lexists(path):
        return
    current = path.read_bytes() if path.is_file() and not path.is_symlink() else None
    if current != data:
        raise AgentsError(
            f"{HOOK_SCRIPT} holds a file papita did not install, and the framework hooks would run it; "
            "move it away, or sync with --adopt to replace it with the framework copy"
        )


def _apply_harnesses(
    root: Path,
    manifest: Mapping[str, Any],
    selection: Selection,
    texts: Mapping[str, str],
    result: SyncResult,
    *,
    adopt: bool,
    skipped: set[str],
    skills_linked: bool,
) -> None:
    if texts:
        script = root / HOOK_SCRIPT
        expected = pack_root().joinpath("hooks", "papita_hooks.py").read_bytes()
        if script.is_symlink() or not script.is_file() or script.read_bytes() != expected:
            raise AgentsError(f"{HOOK_SCRIPT} is not the framework copy; refusing to wire hooks to it")
    for rel, text in texts.items():
        _write_if_changed(root, rel, text, result)
    if "claude" in selection.harnesses:
        for skill in () if skills_linked else selected_skills(manifest, selection):
            target = f"../../.cursor/skills/{skill}"
            _symlink(root, f"{CLAUDE_SKILLS}/{skill}", target, result, adopt=adopt, skipped=skipped)
        for skill in () if skills_linked else retired_skills(manifest):
            _unlink_retired_skill(root, skill, result)
        _ensure_import(root, "CLAUDE.md", f"@{CLAUDE_ADAPTER}", result)
    if "codex" in selection.harnesses:
        _symlink(root, "AGENTS.md", ".cursor/AGENTS.md", result, adopt=adopt, skipped=skipped)


def _is_link_path(rel: str) -> bool:
    return rel == "AGENTS.md" or rel.startswith(f"{CLAUDE_SKILLS}/")


def _skills_dir_linked(root: Path) -> bool:
    """Whether ``.claude/skills`` is itself a symlink to this repository's ``.cursor/skills``."""
    path = root / CLAUDE_SKILLS
    if not path.is_symlink() or (root / ".claude").is_symlink():
        return False
    if os.readlink(path).rstrip("/") != "../.cursor/skills":
        return False
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _plan_links(root: Path, manifest: Mapping[str, Any], selection: Selection) -> bool:
    """Check every symlink sync would create or remove before anything is written.

    Returns:
        True when ``.claude/skills`` already links the whole ``.cursor/skills`` folder, so no
        per-skill links are needed.
    """
    links: list[str] = []
    skills_linked = "claude" in selection.harnesses and _skills_dir_linked(root)
    if "claude" in selection.harnesses and not skills_linked:
        skills = [*selected_skills(manifest, selection), *retired_skills(manifest)]
        links.extend(f"{CLAUDE_SKILLS}/{skill}" for skill in skills)
    if "codex" in selection.harnesses:
        links.append("AGENTS.md")
    for link in links:
        check_no_symlinked_parent(root, link)
    return skills_linked


def _unlink_retired_skill(root: Path, skill: str, result: SyncResult) -> None:
    link = f"{CLAUDE_SKILLS}/{skill}"
    path = root / link
    check_no_symlinked_parent(root, link)
    if not path.is_symlink() or os.readlink(path) != f"../../.cursor/skills/{skill}":
        return
    skill_dir = root / ".cursor" / "skills" / skill
    if skill_dir.is_dir() and any(item.is_file() for item in skill_dir.rglob("*")):
        return
    path.unlink()
    result.removed.append(link)


def sync(root: Path, *, dry_run: bool = False, adopt: bool = False) -> SyncResult:
    """Render the agent pack into ``root`` and update the lock.

    A file that already exists at a managed path but was never installed by papita is left
    alone (and reported by ``verify``) unless ``adopt`` is true.
    """
    try:
        return _sync(root, dry_run=dry_run, adopt=adopt)
    except OSError as exc:
        raise AgentsError(f"sync failed: {exc}") from exc


def _sync(root: Path, *, dry_run: bool, adopt: bool) -> SyncResult:
    manifest = load_manifest()
    selection = select(root, manifest, load_project(root))
    planned = render_files(manifest, selection)
    result = SyncResult()
    _check_json_target(root, LOCK_FILE)
    old_lock = read_lock(root)
    previous = lock_files(old_lock.get("files"))
    _check_hook_script(root, planned[HOOK_SCRIPT], previous, selection, adopt=adopt)
    harness_texts = _plan_harnesses(root, selection)
    skills_linked = _plan_links(root, manifest, selection)
    skipped = _apply_files(root, planned, previous, result, dry_run=dry_run, adopt=adopt)
    if dry_run:
        return result
    _apply_harnesses(
        root,
        manifest,
        selection,
        harness_texts,
        result,
        adopt=adopt,
        skipped=skipped,
        skills_linked=skills_linked,
    )
    lock: dict[str, Any] = {
        "schema": 1,
        "papita_version": __version__,
        "harnesses": list(selection.harnesses),
        "stack": list(selection.stack),
        "components": list(selection.components),
        "files": files_for_lock({rel: _sha(data) for rel, data in planned.items() if rel not in skipped}),
    }
    if skipped:
        lock["unadopted"] = sorted(skipped)
    vendor = old_lock.get("vendor")
    if vendor:
        lock["vendor"] = vendor
    _write_if_changed(root, LOCK_FILE, _dump(lock), result)
    return result


def _write_if_changed(root: Path, rel: str, text: str, result: SyncResult) -> None:
    path = root / rel
    if path.is_file() and not path.is_symlink() and path.read_text(encoding="utf-8") == text:
        return
    safe_write(root, rel, text.encode("utf-8"))
    result.written.append(rel)


def _ensure_import(root: Path, rel: str, line: str, result: SyncResult) -> None:
    path = root / rel
    if not os.path.lexists(path):
        safe_write(root, rel, f"{line}\n".encode())
        result.written.append(rel)
    elif not path.is_file() or line not in path.read_text(encoding="utf-8"):
        result.notes.append(f"{rel} exists; add the line '{line}' so Claude Code loads the framework rules")


def init(root: Path, *, adopt: bool = False) -> SyncResult:
    """Create the project-owned files if missing, then sync (``adopt`` as for :func:`sync`)."""
    created = []
    try:
        for rel, data in (
            (PROJECT_FILE, PROJECT_TEMPLATE.encode()),
            (".cursor/AGENTS.md", pack_root().joinpath("templates", "AGENTS.md").read_bytes()),
        ):
            if not os.path.lexists(root / rel):
                safe_write(root, rel, data)
                created.append(rel)
    except OSError as exc:
        raise AgentsError(f"init failed: {exc}") from exc
    result = sync(root, adopt=adopt)
    result.written[:0] = created
    return result


# --------------------------------------------------------------------------------- verify


def verify(root: Path) -> list[str]:
    """Problems with the installed pack: drift, missing hooks, stale version."""
    try:
        return _verify(root)
    except OSError as exc:
        raise AgentsError(f"verify failed: {exc}") from exc


def _verify(root: Path) -> list[str]:
    lock = read_lock(root)
    if not lock:
        return [f"{LOCK_FILE} not found; run `papita agents init`"]
    problems = []
    prefixes = managed_prefixes()
    for rel, digest in sorted(lock_files(lock.get("files")).items()):
        path = root / rel
        try:
            check_rel_path(root, rel, prefixes, MANAGED_FILES)
        except AgentsError as exc:
            problems.append(f"{LOCK_FILE}: {exc}")
            continue
        if path.is_symlink() or not path.is_file():
            problems.append(f"{rel}: missing")
        elif _sha(path.read_bytes()) != digest:
            problems.append(f"{rel}: modified since the last sync")
    unadopted = lock.get("unadopted")
    for rel in unadopted if isinstance(unadopted, list) else ():
        path = root / str(rel)
        if os.path.lexists(path) and not path.is_symlink() and _is_link_path(str(rel)):
            problems.append(f"{rel}: a project file occupies this symlink path; move it away and sync again")
        else:
            problems.append(
                f"{rel}: a project file occupies this managed path; sync with adopt to replace it"
            )
    harnesses = lock.get("harnesses")
    checks = (
        ("cursor", ".cursor/hooks.json", cursor_hooks()),
        ("claude", ".claude/settings.json", claude_hooks()),
    )
    for harness, rel, expected in checks:
        if isinstance(harnesses, list) and harness in harnesses:
            try:
                hooks = hook_section(_load_json(root / rel), rel)
            except AgentsError as exc:
                problems.append(str(exc))
                continue
            problems.extend(_hook_problems(rel, hooks, expected))
    from papita.cli.vendor import verify_vendor  # noqa: PLC0415 - vendor imports this module

    problems.extend(verify_vendor(root))
    return problems


def version_warning(root: Path) -> str | None:
    """Return an advisory note when the lock was synced with a different papita version."""
    lock_path = root / LOCK_FILE
    if not lock_path.exists():
        return None
    try:
        lock = _load_json(lock_path)
    except AgentsError:
        return None
    recorded = lock.get("papita_version")
    if recorded == __version__:
        return None
    return (
        f"warning: {LOCK_FILE} was synced with papita {recorded}, installed {__version__}; "
        "run `papita agents sync` when ready"
    )


def _hook_problems(rel: str, hooks: Mapping[str, list[Any]], expected: Mapping[str, list[Any]]) -> list[str]:
    """Compare the framework's entries in a hooks/settings file with the pack, event by event."""
    ours = {event: [entry for entry in entries if _is_ours(entry)] for event, entries in hooks.items()}
    ours = {event: entries for event, entries in ours.items() if entries}
    if not ours:
        return [f"{rel}: framework hooks are missing"]
    changed = sorted(event for event in {*ours, *expected} if ours.get(event, []) != expected.get(event, []))
    if not changed:
        return []
    return [f"{rel}: framework hooks for {', '.join(changed)} differ from the pack; run `papita agents sync`"]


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
