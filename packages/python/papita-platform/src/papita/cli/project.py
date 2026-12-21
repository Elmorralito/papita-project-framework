"""``papita doctor project``: static checks of a consumer repo's platform contract."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

REQUIRED_FILES = (".gitignore", "README.md")
DELIVERY_CONTRACTS = (".papita/helm.yaml", ".papita/compose.yaml")
RECOMMENDED_FILES = (".pre-commit-config.yaml", ".github/CODEOWNERS", "SECURITY.md")
_USES = re.compile(r"^\s*-?\s*uses:\s*['\"]?([^'\"\s#]+)")
_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")  # SHA-1 or SHA-256 repositories
# Event fields an outside contributor controls (titles, bodies, branch names, commit metadata).
_UNTRUSTED_LEAVES = (
    "title",
    "body",
    "message",
    "email",
    "head_ref",
    "head_branch",
    "page_name",
    r"head\.ref",
    r"head\.label",
    r"author\.name",
    r"committer\.name",
    r"head\.repo\.default_branch",
    "display_title",
)
_UNTRUSTED_REFERENCE = re.compile(
    r"\bgithub\.(?:head_ref|event(?:\.[\w*-]+|\[[^\]\s]{0,64}\]){0,16}?\.(?:"
    + "|".join(_UNTRUSTED_LEAVES)
    + r"))(?![\w-])"
)
_FORBIDDEN_WORKFLOW = (
    (re.compile(r"^(?!\s*#).*\bpull_request_target\b", re.MULTILINE), "pull_request_target trigger"),
    (re.compile(r"^(?!\s*#).*secrets:\s*inherit", re.MULTILINE), "secrets: inherit"),
)
_KEY_LINE = re.compile(r"(?P<indent> *)(?P<dash>(?:- +)*)['\"]?(?P<key>[\w-]+)['\"]? *:(?: +|$)(?P<value>.*)")
_FLOW_RUN = re.compile(r"[{,] *['\"]?run['\"]? *:")
# A key whose line holds no scalar (only an anchor, tag or comment) opens a nested block.
_NESTED_VALUE = re.compile(r" *(?:[&!][^\s#]* *)*(?:#.*)?")
_GITHUB_SCRIPT = re.compile(r"['\"]?actions/github-script@")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _shell_values(text: str) -> Iterator[str]:
    """``run:`` values, and ``script:`` inputs of ``actions/github-script`` steps, in a workflow.

    The YAML is followed by indentation: a scalar value runs on while lines are blank or
    indented deeper than its key (block scalars included), and a key belongs to the mapping
    at its column. Steps written as flow mappings (``- {run: ...}``) yield their whole line.
    """
    lines = text.splitlines()
    stack: list[tuple[int, int]] = []  # (key column, mapping id), innermost last
    last_key: list[str] = []  # by mapping id
    opened_by: dict[int, tuple[int, str]] = {}  # mapping id -> (parent mapping id, parent key)
    uses: dict[int, str] = {}
    scripts: list[tuple[int, str]] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        match = _KEY_LINE.match(line)
        if match is None or line.lstrip().startswith("#"):
            if _FLOW_RUN.search(line):
                yield line
            continue
        col = len(match["indent"]) + len(match["dash"])
        while stack and (stack[-1][0] > col or (match["dash"] and stack[-1][0] == col)):
            stack.pop()
        if not stack or stack[-1][0] < col:
            if stack:
                opened_by[len(last_key)] = (stack[-1][1], last_key[stack[-1][1]])
            stack.append((col, len(last_key)))
            last_key.append("")
        mapping = stack[-1][1]
        key, value = match["key"], match["value"]
        last_key[mapping] = key
        if key == "uses":
            uses[mapping] = value
        is_code = key in {"run", "script"}
        if not is_code and _NESTED_VALUE.fullmatch(value):
            continue
        end = i
        while end < len(lines) and (not lines[end].strip() or _indent(lines[end]) > col):
            end += 1
        if is_code:
            body = "\n".join([value, *lines[i:end]])
            if key == "run":
                yield body
            elif mapping in opened_by and opened_by[mapping][1] == "with":
                scripts.append((opened_by[mapping][0], body))
        i = end
    yield from (body for step, body in scripts if _GITHUB_SCRIPT.match(uses.get(step, "")))


def _has_untrusted_expression(value: str) -> bool:
    for part in value.split("${{")[1:]:
        end = part.find("}}")
        if _UNTRUSTED_REFERENCE.search(part if end < 0 else part[:end]):
            return True
    return False


_GITIGNORE_REQUIRED = (".env",)


@dataclass(frozen=True, slots=True)
class Check:
    """Result of one project check."""

    level: str  # "error" | "warn"
    path: str
    message: str

    def __str__(self) -> str:
        return f"[{self.level}] {self.path}: {self.message}"


def _workflow_checks(root: Path) -> Iterator[Check]:
    wf_dir = root / ".github" / "workflows"
    action_files = list((root / ".github").rglob("action.y*ml")) if (root / ".github").is_dir() else []
    files = [*sorted(wf_dir.glob("*.y*ml")), *action_files] if wf_dir.is_dir() else action_files
    for file in files:
        rel = str(file.relative_to(root))
        text = file.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            match = _USES.match(line)
            if not match:
                continue
            ref = match.group(1)
            if ref.startswith(("./", "docker://")):
                if ref.startswith("docker://") and "@sha256:" not in ref:
                    yield Check("error", f"{rel}:{lineno}", f"docker action not pinned by digest: {ref}")
                continue
            _, _, version = ref.partition("@")
            if not _SHA.fullmatch(version):
                yield Check("error", f"{rel}:{lineno}", f"action not pinned to a commit SHA: {ref}")
        for pattern, label in _FORBIDDEN_WORKFLOW:
            if pattern.search(text):
                yield Check("error", rel, f"forbidden workflow pattern: {label}")
        if any(_has_untrusted_expression(value) for value in _shell_values(text)):
            yield Check("error", rel, "forbidden workflow pattern: untrusted event data in expression")
        if not re.search(r"^permissions\s*:", text, re.MULTILINE) and file.parent == wf_dir:
            yield Check("error", rel, "missing top-level permissions block")


def run_project_checks(root: Path) -> list[Check]:
    """Run every check against the repo at ``root``."""
    checks: list[Check] = []
    checks += [Check("error", f, "required file missing") for f in REQUIRED_FILES if not (root / f).exists()]
    if not any((root / name).is_file() for name in DELIVERY_CONTRACTS):
        checks.append(
            Check("error", " | ".join(DELIVERY_CONTRACTS), "required file missing: helm or compose contract")
        )
    checks += [
        Check("warn", f, "recommended file missing") for f in RECOMMENDED_FILES if not (root / f).exists()
    ]
    gitignore = root / ".gitignore"
    if gitignore.is_file():
        lines = {line.strip() for line in gitignore.read_text(encoding="utf-8").splitlines()}
        checks += [
            Check("error", ".gitignore", f"must ignore {entry}")
            for entry in _GITIGNORE_REQUIRED
            if entry not in lines
        ]
    for env_file in root.glob(".env*"):
        if env_file.name not in {".env.example", ".envrc.example"} and _tracked(root, env_file):
            checks.append(Check("error", env_file.name, "environment file is tracked by git"))
    checks += list(_workflow_checks(root))
    return checks


def _tracked(root: Path, path: Path) -> bool:
    import subprocess  # noqa: PLC0415

    result = subprocess.run(  # noqa: S603 - fixed argv
        ["git", "ls-files", "--error-unmatch", str(path.relative_to(root))],  # noqa: S607
        cwd=root,
        capture_output=True,
        check=False,
    )
    return result.returncode == 0
