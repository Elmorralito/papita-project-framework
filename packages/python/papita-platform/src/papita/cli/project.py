"""``papita doctor project``: static checks of a consumer repo's platform contract."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

REQUIRED_FILES = (".papita/helm.yaml", ".gitignore", "README.md")
RECOMMENDED_FILES = (".pre-commit-config.yaml", ".github/CODEOWNERS", "SECURITY.md")
_USES = re.compile(r"^\s*-?\s*uses:\s*['\"]?([^'\"\s#]+)")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_FORBIDDEN_WORKFLOW = (
    (re.compile(r"^(?!\s*#).*\bpull_request_target\b", re.MULTILINE), "pull_request_target trigger"),
    (re.compile(r"^(?!\s*#).*secrets:\s*inherit", re.MULTILINE), "secrets: inherit"),
    (
        re.compile(r"\$\{\{\s*github\.event\.[a-z_.]*(?:title|body|head_ref|message)"),
        "untrusted event data in expression",
    ),
)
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
        if not re.search(r"^permissions\s*:", text, re.MULTILINE) and file.parent == wf_dir:
            yield Check("error", rel, "missing top-level permissions block")


def run_project_checks(root: Path) -> list[Check]:
    """Run every check against the repo at ``root``."""
    checks: list[Check] = []
    checks += [Check("error", f, "required file missing") for f in REQUIRED_FILES if not (root / f).exists()]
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
