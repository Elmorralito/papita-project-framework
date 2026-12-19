"""Scan a tree for identifiers that must never land in a public repo.

Complements gitleaks (credentials) with *infrastructure identifiers*: private IPs,
tailnet hostnames, personal emails, AWS account ids, Cognito pool ids. Findings are
printed masked so the scanner itself never re-leaks them into CI logs.
"""

from __future__ import annotations

import ipaddress
import os
import re
import subprocess
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

ALLOW_MARKER = "papita: allow-secret"
ALLOWLIST_FILE = Path(".papita/doctor-allowlist.txt")
SKIP_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "dist",
        "build",
        ".tmp",
        "__pycache__",
        ".next",
        "coverage",
        ".papita-framework",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        ".worktrees",
    }
)
SKIP_SUFFIXES = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".woff", ".woff2", ".lock"}
)
MAX_FILE_BYTES = 1_000_000
_BLOB_MODES = frozenset({"100644", "100755", "120000"})

_DOC_NETS = tuple(
    ipaddress.ip_network(n)
    for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/32", "127.0.0.0/8")
)
_PRIVATE_RANGES = (
    "10.0.0.0/8",  # papita: allow-secret
    "172.16.0.0/12",  # papita: allow-secret
    "192.168.0.0/16",  # papita: allow-secret
    "100.64.0.0/10",  # papita: allow-secret
    "fc00::/7",  # papita: allow-secret
)
_PRIVATE_NETS = tuple(ipaddress.ip_network(n) for n in _PRIVATE_RANGES)
# Publicly documented provider constants inside private ranges; they identify no network.
_WELL_KNOWN_ADDRESSES = frozenset({ipaddress.ip_address("fd00:ec2::254")})  # AWS IMDS (IPv6)
_ALLOWED_EMAIL_DOMAINS = re.compile(
    r"@(?:[a-z0-9-]+\.)*(?:example\.(?:com|org|net|internal)|example|invalid|test|localhost)$"
    r"|@users\.noreply\.github\.com$|^no-?reply@github\.com$",
    re.IGNORECASE,
)

# A trailing '.' ends a sentence, so only '.<digit>' (a longer dotted number) disqualifies.
_IPV4 = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?:/\d{1,2})?(?!\d|\.\d)")
# Unique local IPv6 candidates (see _PRIVATE_RANGES); each one is confirmed with ipaddress.
_IPV6_ULA = re.compile(
    r"(?<![0-9a-f:])(f[cd][0-9a-f]{2}(?::[0-9a-f]{0,4}){2,7})(?:/\d{1,3})?(?![0-9a-f:])", re.I
)
# Home-directory names that identify no one (CI runners, container users, doc placeholders).
GENERIC_HOME_USERS = frozenset(
    {"user", "username", "runner", "ubuntu", "app", "node", "nonroot", "me", "you"}
)
# Matches start only where a hostname-like run starts, so a long dotted run is scanned once
# rather than once per label.
_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "tailnet-hostname",
        re.compile(r"(?<![a-z0-9.-])(?:[a-z0-9-]{1,63}\.)+ts\.net\b", re.IGNORECASE),
    ),
    ("email", re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("aws-account-arn", re.compile(r"\barn:aws[a-z-]*:[a-z0-9-]+:[a-z0-9-]*:(\d{12}):")),
    ("aws-account-id", re.compile(r"(?i)\b(?:account[_-]?id|aws_account)\b[\"'\s:=]+(\d{12})\b")),
    ("cognito-pool-id", re.compile(r"\b[a-z]{2}-[a-z]+-\d_[A-Za-z0-9]{9}\b")),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("private-key", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("mac-address", re.compile(r"\b(?:[0-9a-f]{2}:){5}[0-9a-f]{2}\b", re.IGNORECASE)),
    ("local-path", re.compile(r"(?<![\w.])(?:/Users|/home)/([A-Za-z0-9._-]+)(?![A-Za-z0-9._-])")),
    ("local-path", re.compile(r"\b[A-Za-z]:\\{1,2}Users\\{1,2}([A-Za-z0-9._-]+)", re.IGNORECASE)),
)


@dataclass(frozen=True, slots=True)
class Finding:
    """One suspicious value (stored masked)."""

    path: Path
    line: int
    rule: str
    masked: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.rule}: {self.masked}"


def mask(value: str) -> str:
    """Keep only enough of ``value`` to locate it."""
    if len(value) <= 6:
        return "*" * len(value)
    return f"{value[:3]}{'*' * (len(value) - 5)}{value[-2:]}"


def _private_ip(candidate: str) -> bool:
    try:
        addr = ipaddress.ip_address(candidate)
    except ValueError:
        return False
    if addr in _WELL_KNOWN_ADDRESSES or any(addr in net for net in _DOC_NETS):
        return False
    return any(addr in net for net in _PRIVATE_NETS)


def scan_text(text: str, path: Path, allow: frozenset[str] = frozenset()) -> Iterator[Finding]:
    """Yield findings for one file's contents."""
    for lineno, line in enumerate(text.splitlines(), start=1):
        if ALLOW_MARKER in line:
            continue
        for ip_pattern in (_IPV4, _IPV6_ULA):
            for match in ip_pattern.finditer(line):
                value = match.group(1)
                if _private_ip(value) and value not in allow:
                    yield Finding(path, lineno, "private-ip", mask(value))
        lowered = line.lower()
        for rule, pattern in _RULES:
            if rule == "tailnet-hostname" and ".ts.net" not in lowered:
                continue
            for match in pattern.finditer(line):
                value = match.group(1) if pattern.groups else match.group(0)
                if value in allow:
                    continue
                if rule == "email" and _ALLOWED_EMAIL_DOMAINS.search(value):
                    continue
                if rule == "mac-address" and value.lower() in {"00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"}:
                    continue
                if rule == "local-path" and value.lower() in GENERIC_HOME_USERS:
                    continue
                yield Finding(path, lineno, rule, mask(value))


def load_allowlist(root: Path) -> frozenset[str]:
    """Exact values allowed by ``.papita/doctor-allowlist.txt`` (one per line, ``#`` comments)."""
    file = root / ALLOWLIST_FILE
    if not file.is_file():
        return frozenset()
    return frozenset(
        line.strip()
        for line in file.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    )


def _has_git_ancestor(root: Path) -> bool:
    resolved = root.resolve()
    return any((parent / ".git").exists() for parent in (resolved, *resolved.parents))


def _git_worktree_files(root: Path) -> list[Path] | None:
    """Return tracked and unignored untracked files under ``root``, or ``None`` if not in git."""
    if not _has_git_ancestor(root):
        return None
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],  # noqa: S607
            cwd=root,
            check=True,
            capture_output=True,
        ).stdout.decode()
    except (OSError, UnicodeDecodeError, subprocess.CalledProcessError):
        return None
    files: list[Path] = []
    for rel in out.split("\0"):
        if not rel:
            continue
        rel_path = Path(rel)
        if SKIP_DIRS.intersection(rel_path.parts):
            continue
        if rel_path.suffix.lower() in SKIP_SUFFIXES:
            continue
        path = root / rel_path
        if not path.is_symlink() and path.is_file():
            files.append(path)
    return sorted(files)


def _walk(root: Path, *, include_ignored: bool = False) -> list[Path]:
    """Files under ``root``, respecting ``.gitignore`` in git repos and pruning :data:`SKIP_DIRS`."""
    if not include_ignored:
        git_files = _git_worktree_files(root)
        if git_files is not None:
            return git_files
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if name not in SKIP_DIRS]
        for name in filenames:
            if name in SKIP_DIRS:
                continue
            path = Path(dirpath, name)
            if path.suffix.lower() not in SKIP_SUFFIXES and not path.is_symlink() and path.is_file():
                files.append(path)
    return sorted(files)


def staged_files(root: Path) -> list[Path]:
    """Files staged in git (added/copied/modified/renamed), relative to ``root``."""
    out = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR", "--relative", "-z"],  # noqa: S607
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout.decode()
    return [root / name for name in out.split("\0") if name]


def _staged_blob_names(root: Path) -> set[str]:
    """Index paths whose entry is a file blob, so submodule gitlinks (mode 160000) are left out."""
    out = subprocess.run(
        ["git", "ls-files", "--stage", "-z"],  # noqa: S607
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout.decode()
    names = set()
    for entry in out.split("\0"):
        meta, tab, name = entry.partition("\t")
        if tab and meta.split(" ", 1)[0] in _BLOB_MODES:
            names.add(name)
    return names


def _read_worktree(path: Path) -> str | None:
    if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None


def _read_staged(root: Path, path: Path) -> str | None:
    """The staged blob (``git cat-file blob :./<path>``), which is what a commit would contain."""
    blob = subprocess.run(  # noqa: S603 - fixed argv, path comes from git itself
        ["git", "cat-file", "blob", f":./{path.relative_to(root).as_posix()}"],  # noqa: S607
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout
    if len(blob) > MAX_FILE_BYTES:
        return None
    try:
        return blob.decode("utf-8")
    except UnicodeDecodeError:
        return None


def scan_paths(
    root: Path,
    paths: Iterable[Path] | None = None,
    *,
    staged: bool = False,
    include_ignored: bool = False,
) -> list[Finding]:
    """Scan ``paths`` (default: the whole tree, or every staged file with ``staged=True``).

    With ``staged=True`` the index version of each path is scanned instead of the working
    tree, so a value removed locally but still staged is caught; paths without a file blob in
    the index (submodules, unstaged paths) are skipped. Unless ``include_ignored=True`` or
    explicit ``paths`` are passed, gitignored files in git repositories are skipped.
    """
    allow = load_allowlist(root)
    findings: list[Finding] = []
    if paths is None:
        paths = staged_files(root) if staged else _walk(root, include_ignored=include_ignored)
    if staged:
        blobs = _staged_blob_names(root)
        paths = [path for path in paths if path.relative_to(root).as_posix() in blobs]
    for path in paths:
        if path.relative_to(root) == ALLOWLIST_FILE:
            continue
        text = _read_staged(root, path) if staged else _read_worktree(path)
        if text is not None:
            findings.extend(scan_text(text, path.relative_to(root), allow))
    return findings
