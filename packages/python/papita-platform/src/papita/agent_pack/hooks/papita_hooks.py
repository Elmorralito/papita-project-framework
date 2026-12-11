#!/usr/bin/env python3
"""Agent hooks installed by ``papita agents sync`` (stdlib only, Python >= 3.12).

Usage: ``python3 .cursor/hooks/papita_hooks.py <check> [--harness cursor|claude]`` with the
hook event JSON on stdin. Checks:

- ``read-guard``: deny reads of secret-bearing files (fails closed).
- ``shell-gate``: deny secret dumps and guard bypasses; ask a human before commits, pushes,
  deploys, cluster or infrastructure mutations, migrations and publishing (fails closed).
- ``mcp-gate``: allow read-only MCP tools; ask a human for anything that writes.
- ``post-edit``: after a write, scan the file for secrets and remind the agent of the
  framework rules for the component it touched (never prints matched values).
- ``session-start``: report agent-pack drift and point the agent at the framework guides.

Decisions are pure functions so they can be unit-tested; ``main`` only does I/O.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import re
import shlex
import sys
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

PROJECT_FILE = ".papita/project.toml"
LOCK_FILE = "agents.lock.json"
MAX_SCAN_BYTES = 1_048_576

ALLOW, ASK, DENY = "allow", "ask", "deny"


@dataclass(frozen=True, slots=True)
class Decision:
    """Outcome of a gate: ``allow``, ``ask`` (human approval) or ``deny``."""

    permission: str
    reason: str = ""


# ---------------------------------------------------------------------------- secret paths

_SECRET_SUFFIXES = (
    ".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx",
    ".tfvars", ".tfvars.json", ".tfstate", ".tfstate.backup",
)  # fmt: skip
_SECRET_NAMES = frozenset(
    {
        "mcp.json", ".netrc", ".pgpass", ".pypirc", ".git-credentials", "credentials.json",
        "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "service-account.json",
    }
)  # fmt: skip
_SAFE_ENV_MARKERS = ("example", "sample", "template", "dist", "defaults")
_SECRET_DIRS = frozenset({"secrets", ".secrets"})


def is_secret_path(path: str) -> bool:
    """True when ``path`` names a file that holds credentials or environment secrets."""
    if not path:
        return False
    posix = PurePosixPath(path.replace("\\", "/"))
    name = posix.name.lower()
    parts = [part.lower() for part in posix.parts]
    is_env = name == ".env" or name.startswith(".env.") or name.endswith(".env")
    return any(
        (
            any(part in _SECRET_DIRS for part in parts[:-1]),
            ".kube" in parts or "kubeconfig" in name,
            ".aws" in parts and name in {"credentials", "config"},
            ".docker" in parts and name == "config.json",
            name in _SECRET_NAMES,
            name.endswith(_SECRET_SUFFIXES),
            is_env and not any(marker in name for marker in _SAFE_ENV_MARKERS),
        )
    )


def read_guard(path: str) -> Decision:
    """Decide whether the agent may read ``path``."""
    if is_secret_path(path):
        return Decision(
            DENY,
            f"'{PurePosixPath(path).name}' may contain secrets; agents must not read it. "
            "Use the matching .env.example or ask the human for the non-secret detail you need.",
        )
    return Decision(ALLOW)


# ------------------------------------------------------------------------------ shell gate

_READ_VERBS = frozenset(
    {
        "cat", "less", "more", "head", "tail", "bat", "grep", "egrep", "rg", "ag", "sed", "awk",
        "cut", "sort", "uniq", "strings", "xxd", "od", "hexdump", "base64", "cp", "mv", "scp",
        "rsync", "tar", "zip", "source", ".", "open", "code", "vim", "vi", "nano", "jq", "yq",
        "python", "python3", "node", "curl", "nl", "diff", "tee",
    }
)  # fmt: skip
_SECRET_VAR = re.compile(
    r"\$\{?[A-Za-z_]*(SECRET|TOKEN|PASSWORD|PASSWD|PRIVATE|CREDENTIAL|API_?KEY|DSN|DATABASE_URL)",
    re.IGNORECASE,
)
_DENY_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(^|[;&|]\s*)(printenv|env)(\s*$|\s*[;&|])"), "dumps the environment"),
    (re.compile(r"(^|[;&|]\s*)(export\s+-p|declare\s+-x|set)\s*($|[;&|])"), "dumps the environment"),
    (re.compile(r"\bkubectl\b.*\bconfig\s+view\b.*--raw"), "prints cluster credentials"),
    (re.compile(r"\bkubectl\b.*\bget\s+secrets?\b.*(-o|--output)"), "prints Kubernetes secret data"),
    (re.compile(r"\bgh\s+auth\s+token\b"), "prints a GitHub token"),
    (re.compile(r"\baws\s+configure\s+(get|export-credentials)\b"), "prints cloud credentials"),
    (re.compile(r"\baws\s+secretsmanager\s+get-secret-value\b"), "prints a stored secret"),
    (re.compile(r"\baws\s+ssm\s+get-parameters?\b.*--with-decryption"), "prints a stored secret"),
    (re.compile(r"\b(vault\s+(kv\s+get|read)|op\s+(read|item\s+get))\b"), "prints a stored secret"),
    (re.compile(r"\bsecurity\s+find-(generic|internet)-password\b.*\s-w\b"), "prints a keychain secret"),
    (re.compile(r"\bdocker[- ]compose\b(?!.*(-q|--quiet)).*\bconfig\b"), "prints interpolated env"),
    (re.compile(r"\b(curl|wget)\b[^|]*\|\s*(sudo\s+)?(ba|z|k)?sh\b"), "pipes a download into a shell"),
    (re.compile(r"--no-verify\b"), "bypasses git hooks"),
    (re.compile(r"\bgit\s+push\b.*\s(-f|--force)\b(?!-with-lease)"), "force-pushes without a lease"),
    (re.compile(r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f?\s+(/|~|\$HOME)(\s|$)"), "deletes a root or home tree"),
)
_ASK_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bgit\s+(commit|push|tag|merge|rebase|cherry-pick|revert|am)\b"), "changes git history"),
    (
        re.compile(r"\bgit\s+(reset\s+--hard|clean\s+-[a-z]*f|branch\s+-D|filter-(repo|branch))"),
        "discards work",
    ),
    (
        re.compile(r"\bgh\s+(pr\s+(create|merge|close|edit)|release|issue\s+(create|close|edit)|repo\s+)"),
        "writes to GitHub",
    ),
    (re.compile(r"\bhelm\s+(install|upgrade|uninstall|rollback|delete)\b"), "changes a cluster release"),
    (
        re.compile(
            r"\bkubectl\b.*\b(apply|create|delete|patch|edit|replace|scale|drain|cordon|uncordon|"
            r"label|annotate|exec|cp|set|rollout\s+(restart|undo|pause|resume))\b"
        ),
        "mutates a cluster",
    ),
    (
        re.compile(r"\b(terraform|tofu)\s+(apply|destroy|import|taint|state\s+(rm|mv|push))\b"),
        "changes infrastructure",
    ),
    (re.compile(r"\bargocd\s+app\s+(sync|delete|rollback|set|patch)\b"), "changes a GitOps app"),
    (re.compile(r"\balembic\b.*\b(upgrade|downgrade|stamp)\b"), "runs a database migration"),
    (re.compile(r"\bpapita\b.*\brelease\s+prepare\b"), "creates a release commit and tag"),
    (re.compile(r"\bpapita\b.*\bagents\s+(install|remove)\b"), "adds or removes third-party hook code"),
    (re.compile(r"\b(docker|podman)\s+push\b"), "publishes an image"),
    (
        re.compile(r"\b(npm|pnpm|yarn)\s+publish\b|\bpoetry\s+publish\b|\btwine\s+upload\b"),
        "publishes a package",
    ),
    (re.compile(r"(^|[;&|]\s*)(ssh|scp|sftp)\s"), "connects to a remote host"),
)  # fmt: skip


def _segments(command: str) -> list[list[str]]:
    segments: list[list[str]] = []
    for chunk in re.split(r"\|\||&&|[;|&\n]", command):
        try:
            words = shlex.split(chunk, comments=True)
        except ValueError:
            words = chunk.split()
        if words:
            segments.append(words)
    return segments


def _touches_secret_file(command: str) -> bool:
    for words in _segments(command):
        verb = PurePosixPath(words[0]).name
        operands = [w.lstrip("<>@") for w in words[1:]] + re.findall(r"[<>]\s*(\S+)", " ".join(words))
        if any(is_secret_path(op) for op in operands) and (verb in _READ_VERBS or "<" in " ".join(words)):
            return True
    return False


def shell_gate(command: str) -> Decision:
    """Decide whether the agent may run ``command`` without a human."""
    text = command.strip()
    if not text:
        return Decision(ALLOW)
    if _touches_secret_file(text):
        return Decision(DENY, "This command reads a secret-bearing file. Use the .env.example instead.")
    if re.search(r"\b(echo|printf)\b", text) and _SECRET_VAR.search(text):
        return Decision(DENY, "This command would print a secret environment variable.")
    for pattern, why in _DENY_PATTERNS:
        if pattern.search(text):
            return Decision(DENY, f"Blocked: this command {why}.")
    for pattern, why in _ASK_PATTERNS:
        if pattern.search(text):
            return Decision(ASK, f"Human approval required: this command {why}.")
    return Decision(ALLOW)


# -------------------------------------------------------------------------------- MCP gate

_DESTRUCTIVE_VERBS = frozenset(
    {
        "delete", "destroy", "drop", "remove", "rm", "purge", "wipe", "erase", "shutdown",
        "reboot", "poweroff", "halt", "stop", "kill", "terminate", "rollback", "revoke",
        "reset", "format", "truncate", "uninstall", "apply", "stopall", "decommission",
    }
)  # fmt: skip
_READ_VERBS_MCP = frozenset(
    {
        "get", "list", "describe", "read", "check", "status", "search", "fetch", "show",
        "smoke", "health", "query", "find", "inspect", "count", "version", "whoami", "view",
        "discover", "summary", "verify", "info", "lookup", "browse", "snapshot", "logs",
    }
)  # fmt: skip


def _short_tool_name(tool_name: str) -> str:
    return tool_name.rpartition("__")[2] if tool_name.startswith("mcp__") else tool_name


def _tool_words(tool_name: str) -> list[str]:
    name = _short_tool_name(tool_name)
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    return [word for word in re.split(r"[^A-Za-z0-9]+", name.lower()) if word]


def mcp_gate(tool_name: str, tool_input: Mapping[str, Any], allow_globs: Iterable[str] = ()) -> Decision:
    """Allow read-only MCP tools; route anything else to a human."""
    short = _short_tool_name(tool_name)
    words = _tool_words(tool_name)
    if any(word in _DESTRUCTIVE_VERBS for word in words):
        return Decision(ASK, f"'{short}' looks DESTRUCTIVE; a human must approve this exact call.")
    if tool_input.get("confirm") is True or tool_input.get("plan_only") is False:
        return Decision(ASK, f"'{short}' is being confirmed; a human must approve it.")
    if any(fnmatch.fnmatchcase(short, pattern) for pattern in allow_globs):
        return Decision(ALLOW)
    if any(word in _READ_VERBS_MCP for word in words[:2]):
        return Decision(ALLOW)
    return Decision(ASK, f"'{short}' may write; a human must approve it.")


# ------------------------------------------------------------------------------- post-edit

_CONTENT_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"), "a private key block"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "a cloud access key id"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"), "a GitHub token"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), "a chat-platform token"),
    (re.compile(r"\beyJ[\w-]{8,}\.eyJ[\w-]{8,}\.[\w-]{8,}\b"), "a JWT"),
    (
        re.compile(
            r"(?i)\b(password|passwd|secret|token|api[_-]?key|private[_-]?key)\b\s*[:=]\s*"
            r"['\"](?!<|\$\{|\{\{|changeme|example|placeholder|xxx)[^'\"\s]{8,}['\"]"
        ),
        "a hard-coded credential",
    ),
    (
        re.compile(r"\b(?:10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])|192\.168|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))\.\d{1,3}\.\d{1,3}\b"),
        "a private or CGNAT IP address",
    ),
    (re.compile(r"\b[\w.-]+\.ts\.net\b"), "a tailnet hostname"),
    (
        re.compile(
            r"(?<![\w.])(?:/Users|/home)/(?!(?:user|username|runner|ubuntu|app|node|nonroot)/)[\w.-]+/"
            r"|\b[A-Za-z]:\\{1,2}Users\\{1,2}\w"
        ),
        "a local machine path",
    ),
)  # fmt: skip
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+\.)+[A-Za-z]{2,}\b")
_SAFE_EMAIL_DOMAINS = (
    "example.com",
    "example.org",
    "example.net",
    "example.invalid",
    "example.internal",
    "users.noreply.github.com",
)
ALLOW_MARKER = "papita: allow-secret"

_REMINDERS: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("*/alembic/versions/*.py", "alembic/versions/*.py", "*/migrations/versions/*.py"),
        "Migration edited: tenant tables need `enable_tenant_rls(...)` and grants in the same revision; "
        "append-only tables use `make_append_only(...)`; keep `assert_rls_coverage` green and never run "
        "the migration against a shared database without human approval.",
    ),
    (
        ("*/domain/*.py", "domain/*.py"),
        "Domain code edited: no framework or I/O imports (FastAPI, SQLAlchemy, Redis, HTTP); "
        "`assert_layer_imports` enforces it.",
    ),
    (
        ("*/presentation/*.py", "*/routers/*.py", "*/api/*.py"),
        "API code edited: routers only validate, authorize, map schemas and call a use case; unsafe "
        "methods depend on `IdempotencyKey`; errors are `PlatformError`s rendered by the envelope.",
    ),
    (
        (".github/workflows/*.yml", ".github/workflows/*.yaml", ".github/actions/*"),
        "Workflow edited (human approval needed to keep this change): pin actions by commit SHA, set a "
        "top-level `permissions:` block, never use `pull_request_target` or `secrets: inherit`, pass "
        "inputs through `env:`; run actionlint, zizmor and `papita doctor project`.",
    ),
    (
        ("deploy/*", "charts/*", "*values*.yaml", "*/Chart.yaml", "Chart.yaml"),
        "Chart or values edited: keep the papita-app-lib hardening on, pin images by digest, keep "
        "secrets as External Secret paths only; render with `helm template` and the render check. "
        "Deploying needs the guarded-deploy skill and human approval.",
    ),
    (
        ("*route.ts", "*proxy.ts", "*next.config.*", "*middleware.ts"),
        "BFF edge code edited: use `@papita/next-bff` (createBffProxy, createAuthProxy, cookie helpers); "
        "never add 'unsafe-inline' or 'unsafe-eval' to script-src or forward the browser Cookie header.",
    ),
    (
        ("*.tsx", "*.jsx", "*.css", "*.scss", "design.md", "product.md"),
        "UI code edited: use `@papita/ui` primitives, `--papita-*` tokens and the `@papita/web-core` "
        "client; no domain rules or secrets in the bundle. Check the `ui-heuristics` skill and, when "
        "installed, triage the Impeccable detector findings (fix real issues, never ignore to pass).",
    ),
    (
        ("pyproject.toml", "*/pyproject.toml", "package.json", "*/package.json", "CHANGELOG.md"),
        "Manifest edited: never hand-edit versions or the changelog; `papita release` owns them and "
        "`papita versions check` must stay green.",
    ),
    (
        (".cursor/*", ".claude/*", "CLAUDE.md", "AGENTS.md", LOCK_FILE, PROJECT_FILE),
        "Agent configuration edited: managed files are overwritten by `papita agents sync`; put project "
        "rules in `.cursor/rules/project/`, then run `papita agents sync` and `papita agents verify`.",
    ),
)


def _rel(path: str, root: Path) -> str:
    candidate = Path(path)
    try:
        return candidate.resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        return candidate.as_posix()


def scan_content(text: str) -> list[str]:
    """Return ``line N: <kind>`` findings for secret-looking content (never the values)."""
    findings = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if ALLOW_MARKER in line:
            continue
        for pattern, kind in _CONTENT_RULES:
            if pattern.search(line):
                findings.append(f"line {lineno}: {kind}")
        for match in _EMAIL.finditer(line):
            if not match.group(0).lower().endswith(_SAFE_EMAIL_DOMAINS):
                findings.append(f"line {lineno}: a real-looking email address")
    return findings


def post_edit_context(rel_path: str, content: str | None) -> str:
    """Build the follow-up note for an edit of ``rel_path``; empty when nothing applies."""
    notes = []
    if is_secret_path(rel_path):
        notes.append(
            f"You wrote '{rel_path}', a secret-bearing file. Make sure it is gitignored, never commit it, "
            "and keep real values out of the conversation."
        )
    elif content is not None:
        findings = scan_content(content)
        if findings:
            listed = "; ".join(findings[:10])
            notes.append(
                f"Possible secrets or real identifiers in '{rel_path}' ({listed}). Replace them with "
                "placeholders (192.0.2.0/24, example.com, <owner>) or settings, or mark a reviewed line "
                f"with '{ALLOW_MARKER}'. Do not repeat the values."
            )
    lowered = rel_path.lower()
    for globs, note in _REMINDERS:
        if any(fnmatch.fnmatchcase(lowered, glob.lower()) for glob in globs):
            notes.append(note)
    return "\n".join(f"[papita] {note}" for note in notes)


def _read_text(path: Path) -> str | None:
    try:
        if not path.is_file() or path.stat().st_size > MAX_SCAN_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data[:4096]:
        return None
    return data.decode("utf-8", errors="replace")


# --------------------------------------------------------------------------- session start


def _lock_files(value: Any) -> dict[str, str]:
    if isinstance(value, dict):
        return {str(k): str(v) for k, v in value.items()}
    if isinstance(value, list):
        return {str(item["path"]): str(item["sha256"]) for item in value if isinstance(item, dict)}
    return {}


def lock_drift(root: Path) -> list[str]:
    """Managed files that are missing or edited since the last ``papita agents sync``."""
    lock_path = root / LOCK_FILE
    if not lock_path.is_file():
        return []
    try:
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [LOCK_FILE]
    files = _lock_files(lock.get("files"))
    for pack in lock.get("vendor", {}).values():
        files.update(_lock_files(pack.get("files")))
    drift = []
    for rel, digest in sorted(files.items()):
        path = root / rel
        if not path.is_file():
            drift.append(f"{rel} (missing)")
        elif hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            drift.append(f"{rel} (modified)")
    return drift


def session_context(root: Path) -> str:
    """Orientation note for a new agent session."""
    lines = []
    try:
        lock = json.loads((root / LOCK_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        lock = {}
    components = ", ".join(lock.get("components", [])) or "see .papita/project.toml"
    lines.append(
        f"[papita] This repo uses the Papita framework (components: {components}). Before changing code "
        "that uses a component, read the `papita-framework` skill and its reference for that component."
    )
    lines.append(
        "[papita] Guardrails: ask before commits, pushes, deploys, migrations on shared databases, and "
        "WRITE/DESTRUCTIVE MCP tools; never read .env*, mcp.json, kubeconfigs, keys or tfstate; "
        "AI output stays advisory."
    )
    drift = lock_drift(root)
    if drift:
        lines.append(
            "[papita] Agent pack drift: "
            + ", ".join(drift[:8])
            + ". Run `papita agents verify`, then `papita agents sync` if the change was not intended."
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------------- I/O glue


def _field(data: Mapping[str, Any], *names: str) -> str:
    sources: list[Mapping[str, Any]] = [data]
    tool_input = data.get("tool_input")
    if isinstance(tool_input, Mapping):
        sources.append(tool_input)
    for source in sources:
        for name in names:
            value = source.get(name)
            if isinstance(value, str) and value:
                return value
    return ""


def _mcp_allowlist(root: Path) -> list[str]:
    try:
        data = tomllib.loads((root / PROJECT_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    allow = data.get("agents", {}).get("mcp", {}).get("allow_tools", [])
    return [str(item) for item in allow] if isinstance(allow, list) else []


def render(check: str, harness: str, decision: Decision | None = None, context: str = "") -> dict[str, Any]:
    """Shape the hook response for the harness."""
    if harness == "claude":
        if decision is not None:
            event = "PreToolUse"
            return {
                "hookSpecificOutput": {
                    "hookEventName": event,
                    "permissionDecision": decision.permission,
                    "permissionDecisionReason": decision.reason or "allowed by papita hooks",
                }
            }
        if not context:
            return {}
        event = "SessionStart" if check == "session-start" else "PostToolUse"
        return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": context}}
    if decision is not None:
        body: dict[str, Any] = {"permission": decision.permission}
        if decision.reason:
            body["user_message"] = decision.reason
            body["agent_message"] = decision.reason
        return body
    return {"additional_context": context} if context else {}


def evaluate(check: str, data: Mapping[str, Any], root: Path) -> tuple[Decision | None, str]:
    """Run one check against the hook input."""
    if check == "read-guard":
        return read_guard(_field(data, "file_path", "path", "target_file", "notebook_path")), ""
    if check == "shell-gate":
        return shell_gate(_field(data, "command")), ""
    if check == "mcp-gate":
        tool_input = data.get("tool_input")
        if isinstance(tool_input, str):
            try:
                tool_input = json.loads(tool_input)
            except ValueError:
                tool_input = {}
        args = tool_input if isinstance(tool_input, Mapping) else {}
        return mcp_gate(_field(data, "tool_name", "tool"), args, _mcp_allowlist(root)), ""
    if check == "post-edit":
        path = _field(data, "file_path", "path", "target_file", "notebook_path")
        if not path:
            return None, ""
        rel = _rel(path, root)
        content = None if is_secret_path(rel) else _read_text(root / rel)
        return None, post_edit_context(rel, content)
    if check == "session-start":
        return None, session_context(root)
    raise ValueError(f"unknown check: {check}")


_FAIL_CLOSED = {"read-guard": DENY, "shell-gate": ASK, "mcp-gate": ASK}


def main(argv: list[str] | None = None) -> int:
    """Read the event from stdin, print the response, return the exit code."""
    parser = argparse.ArgumentParser(prog="papita_hooks")
    parser.add_argument(
        "check", choices=["read-guard", "shell-gate", "mcp-gate", "post-edit", "session-start"]
    )
    parser.add_argument("--harness", choices=["cursor", "claude"], default="cursor")
    parser.add_argument("--root", default=".")
    args = parser.parse_args(argv)
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, Mapping):
            data = {}
        decision, context = evaluate(args.check, data, Path(args.root))
    except Exception:  # noqa: BLE001 - a broken hook must fail closed for gates, open otherwise
        fallback = _FAIL_CLOSED.get(args.check)
        decision = Decision(fallback, "papita hook error; a human must approve.") if fallback else None
        context = ""
    print(json.dumps(render(args.check, args.harness, decision, context)))
    if args.harness == "claude" and decision is not None and decision.permission == DENY:
        print(decision.reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
