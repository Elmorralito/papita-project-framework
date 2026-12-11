"""Scan a tree for identifiers that must never land in a public repo.

Complements gitleaks (credentials) with *infrastructure identifiers*: private IPs,
tailnet hostnames, personal emails, AWS account ids, Cognito pool ids. Findings are
printed masked so the scanner itself never re-leaks them into CI logs.
"""

from __future__ import annotations

import ipaddress
import re
import subprocess
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

ALLOW_MARKER = "papita: allow-secret"
ALLOWLIST_FILE = Path(".papita/doctor-allowlist.txt")
SKIP_DIRS = frozenset(
    {".git", "node_modules", ".venv", "venv", "dist", "build", ".tmp", "__pycache__", ".next", "coverage"}
)
SKIP_SUFFIXES = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".woff", ".woff2", ".lock"}
)
MAX_FILE_BYTES = 1_000_000

_DOC_NETS = tuple(
    ipaddress.ip_network(n)
    for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/32", "127.0.0.0/8")
)
_PRIVATE_RANGES = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")  # papita: allow-secret
_PRIVATE_NETS = tuple(ipaddress.ip_network(n) for n in _PRIVATE_RANGES)
_ALLOWED_EMAIL_DOMAINS = re.compile(
    r"@(?:[a-z0-9-]+\.)*(?:example\.(?:com|org|net|internal)|example|invalid|test|localhost)$"
    r"|@users\.noreply\.github\.com$|^noreply@|^no-reply@",
    re.IGNORECASE,
)

_IPV4 = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?:/\d{1,2})?(?![\d.])")
# Home-directory names that identify no one (CI runners, container users, doc placeholders).
GENERIC_HOME_USERS = frozenset(
    {"user", "username", "runner", "ubuntu", "app", "node", "nonroot", "me", "you"}
)
_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("tailnet-hostname", re.compile(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.ts\.net\b", re.IGNORECASE)),
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("aws-account-arn", re.compile(r"\barn:aws[a-z-]*:[a-z0-9-]+:[a-z0-9-]*:(\d{12}):")),
    ("aws-account-id", re.compile(r"(?i)\b(?:account[_-]?id|aws_account)\b[\"'\s:=]+(\d{12})\b")),
    ("cognito-pool-id", re.compile(r"\b[a-z]{2}-[a-z]+-\d_[A-Za-z0-9]{9}\b")),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("private-key", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("mac-address", re.compile(r"\b(?:[0-9a-f]{2}:){5}[0-9a-f]{2}\b", re.IGNORECASE)),
    ("local-path", re.compile(r"(?<![\w.])(?:/Users|/home)/([A-Za-z0-9._-]+)/")),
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
    if any(addr in net for net in _DOC_NETS):
        return False
    return any(addr in net for net in _PRIVATE_NETS)


def scan_text(text: str, path: Path, allow: frozenset[str] = frozenset()) -> Iterator[Finding]:
    """Yield findings for one file's contents."""
    for lineno, line in enumerate(text.splitlines(), start=1):
        if ALLOW_MARKER in line:
            continue
        for match in _IPV4.finditer(line):
            value = match.group(1)
            if _private_ip(value) and value not in allow:
                yield Finding(path, lineno, "private-ip", mask(value))
        for rule, pattern in _RULES:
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


def _walk(root: Path) -> Iterator[Path]:
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if path.is_file() and path.suffix.lower() not in SKIP_SUFFIXES:
            yield path


def staged_files(root: Path) -> list[Path]:
    """Files staged in git (added/copied/modified/renamed)."""
    out = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"],  # noqa: S607
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout.decode()
    return [root / name for name in out.split("\0") if name]


def scan_paths(root: Path, paths: Iterable[Path] | None = None) -> list[Finding]:
    """Scan ``paths`` (default: the whole tree under ``root``)."""
    allow = load_allowlist(root)
    findings: list[Finding] = []
    for path in paths if paths is not None else _walk(root):
        if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
            continue
        if path.relative_to(root) == ALLOWLIST_FILE:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        findings.extend(scan_text(text, path.relative_to(root), allow))
    return findings
