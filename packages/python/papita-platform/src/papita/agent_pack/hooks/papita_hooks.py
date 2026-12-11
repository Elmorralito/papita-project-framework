#!/usr/bin/env python3
"""Agent hooks installed by ``papita agents sync`` (stdlib only, Python >= 3.9).

Usage: ``python3 .cursor/hooks/papita_hooks.py <check> [--harness cursor|claude] [--root DIR]``
with the hook event JSON on stdin. Checks:

- ``read-guard``: deny reads of secret-bearing files (fails closed).
- ``shell-gate``: deny secret dumps and guard bypasses; ask a human before commits, pushes,
  deploys, cluster or infrastructure mutations, migrations and publishing (fails closed).
- ``mcp-gate``: allow read-only MCP tools; ask a human for anything that writes.
- ``post-edit``: after a write, scan the file for secrets and remind the agent of the
  framework rules for the component it touched (never prints matched values).
- ``session-start``: report agent-pack drift and point the agent at the framework guides.

An allowed action produces no decision (``{}``), so the harness's own permission prompts still
apply; the hooks only ever add ``ask`` or ``deny``. On an older interpreter the script still
emits the fail-closed decision. Decisions are pure functions so they can be unit-tested;
``main`` only does I/O. The syntax must stay parseable by old ``python3`` builds, and the
code must run on 3.9: no ``match``, no runtime ``X | Y`` unions, no dataclass ``slots``.
"""

from __future__ import annotations

import argparse
import fnmatch
import glob as globmod
import hashlib
import json
import os
import re
import shlex
import sys
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import islice, product
from pathlib import Path, PurePosixPath
from typing import Any

PROJECT_FILE = ".papita/project.toml"
LOCK_FILE = "agents.lock.json"
MAX_SCAN_BYTES = 1_048_576

ALLOW, ASK, DENY = "allow", "ask", "deny"
_FAIL_CLOSED = {"read-guard": DENY, "shell-gate": ASK, "mcp-gate": ASK}


def fail_closed_response(argv: Sequence[str], reason: str) -> tuple[dict[str, Any], int]:
    """Response and exit code for a hook that cannot run: the gate's fail-closed decision."""
    check = argv[0] if argv else ""
    harness = "cursor"
    for index, arg in enumerate(argv):
        if arg == "--harness" and index + 1 < len(argv):
            harness = argv[index + 1]
        elif arg.startswith("--harness="):
            harness = arg.split("=", 1)[1]
    permission = _FAIL_CLOSED.get(check)
    if permission is None:
        return {}, 0
    if harness == "claude":
        body = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": permission,
                "permissionDecisionReason": reason,
            }
        }
        return body, 2 if permission == DENY else 0
    return {"permission": permission, "user_message": reason, "agent_message": reason}, 0


if sys.version_info < (3, 9):  # noqa: UP036 - old interpreters must still get a fail-closed decision
    _REASON = "papita hooks need Python 3.9+ as python3; a human must approve."
    _BODY, _CODE = fail_closed_response(sys.argv[1:], _REASON)
    print(json.dumps(_BODY))
    if _CODE:
        print(_REASON, file=sys.stderr)
    raise SystemExit(_CODE)


@dataclass(frozen=True)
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
        ".envrc", ".npmrc", ".yarnrc.yml", ".vault-token", ".terraformrc", "terraform.rc",
        ".htpasswd", "application_default_credentials.json",
        "secrets.yaml", "secrets.yml", "secrets.json",
    }
)  # fmt: skip
_SAFE_ENV_MARKERS = ("example", "sample", "template", "dist", "defaults")
_SECRET_DIRS = frozenset({"secrets", ".secrets"})
_SECRET_TREES = frozenset({".ssh", ".gnupg"})
# Representative secret file names used to decide whether a glob could match one.
_SECRET_SAMPLES = (
    ".env", ".env.local", ".env.production", "app.env", ".envrc", "id_rsa", "id_ed25519",
    "server.key", "server.pem", "cert.p12", "prod.tfvars", "terraform.tfstate", "credentials.json",
    "service-account.json", "mcp.json", ".netrc", ".pgpass", ".npmrc", ".pypirc", ".git-credentials",
    "kubeconfig", "secrets.yaml", ".vault-token", ".htpasswd", ".kube/config", ".aws/credentials",
    ".docker/config.json", ".ssh/id_rsa", "secrets/db.yaml", "id_ed25519_work", ".env.bak",
    "terraform.tfstate.1700000000.backup", "gh/hosts.yml",
)  # fmt: skip
_GLOB_CHARS = re.compile(r"[*?\[]")
_BACKUP_SUFFIX = re.compile(r"(?:~|\.(?:bak|orig|old|swp|swo|swx|save|backup|tmp)\d*|\.\d+)$")
_KEY_FILE = re.compile(r"id_(?:rsa|dsa|ecdsa|ed25519)(?:_sk)?(?:[_-][\w-]*)?")
_GH_CONFIG_DIRS = frozenset({"gh", "github cli"})


def _name_variants(name: str) -> list[str]:
    """``name`` plus what it is a backup, editor swap or numbered copy of (``.env.bak`` → ``.env``)."""
    variants = [name]
    for _ in range(4):
        stripped = _BACKUP_SUFFIX.sub("", name)
        if stripped in {name, ""}:
            break
        name = stripped
        variants.append(name)
        if name.startswith(".") and len(name) > 1:
            variants.append(name[1:])
    return variants


def _is_secret_name(name: str) -> bool:
    is_env = name == ".env" or name.startswith(".env.") or name.endswith(".env")
    return any(
        (
            "kubeconfig" in name,
            ".tfstate" in name,
            name in _SECRET_NAMES,
            name.endswith(_SECRET_SUFFIXES),
            _KEY_FILE.fullmatch(name) is not None and ".pub" not in name,
            is_env and not any(marker in name for marker in _SAFE_ENV_MARKERS),
        )
    )


def is_secret_path(path: str) -> bool:
    """True when ``path`` names a file that holds credentials or environment secrets (or a copy of one)."""
    if not path:
        return False
    posix = PurePosixPath(path.replace("\\", "/"))
    name = posix.name.lower()
    parts = [part.lower() for part in posix.parts]
    names = _name_variants(name)
    return any(
        (
            any(part in _SECRET_DIRS for part in parts[:-1]),
            any(part in _SECRET_TREES for part in parts),
            ".kube" in parts,
            ".aws" in parts and bool({"credentials", "config"} & set(names)),
            ".docker" in parts and "config.json" in names,
            bool(_GH_CONFIG_DIRS & set(parts[:-1])) and "hosts.yml" in names,
            "proc" in parts and name == "environ",
            any(_is_secret_name(variant) for variant in names),
        )
    )


def glob_may_match_secret(pattern: str, base: Path | None = None) -> bool:
    """True when the glob ``pattern`` could match a secret file (or does, under ``base``)."""
    if not _GLOB_CHARS.search(pattern):
        return False
    posix = PurePosixPath(pattern.replace("\\", "/"))
    tail = posix.name if len(posix.parts) < 2 else f"{posix.parent.name}/{posix.name}"
    if posix.name.strip("*?") and any(
        fnmatch.fnmatchcase(sample, posix.name) or fnmatch.fnmatchcase(sample, tail)
        for sample in _SECRET_SAMPLES
    ):
        return True
    if base is None:
        return False
    try:
        expanded = globmod.iglob(os.path.join(str(base), os.path.expanduser(pattern)))
        return any(is_secret_path(os.path.relpath(match, str(base))) for match in islice(expanded, 500))
    except (OSError, ValueError):
        return True


def resolves_to_secret(path: str, base: Path | None) -> bool:
    """True when ``path`` (relative to ``base``) is a symlink chain that ends at a secret file."""
    if base is None or not path:
        return False
    try:
        joined = os.path.join(str(base), os.path.expanduser(path))
        real = os.path.realpath(joined)
        if real == os.path.abspath(joined):
            return False
        base_real = os.path.realpath(str(base))
        rel = os.path.relpath(real, base_real) if real.startswith(base_real + os.sep) else real
    except (OSError, ValueError):
        return False
    return is_secret_path(rel)


def read_guard(path: str, root: Path | None = None) -> Decision:
    """Decide whether the agent may read ``path`` (symlinks resolved against ``root``)."""
    if is_secret_path(path) or resolves_to_secret(path, root):
        return Decision(
            DENY,
            f"'{PurePosixPath(path).name}' may contain secrets; agents must not read it. "
            "Use the matching .env.example or ask the human for the non-secret detail you need.",
        )
    return Decision(ALLOW)


# ------------------------------------------------------------------------------ shell gate

_MAX_COMMAND_CHARS = 65_536
_PUNCT = "();<>|&\n`"
_PUNCT_SET = frozenset(_PUNCT)
_INPUT_REDIRECTS = frozenset({"<", "<<", "<<<", "<>", "<&"})
_OUTPUT_REDIRECTS = frozenset({">", ">>", ">&", "&>", "&>>", ">|"})
_REDIRECTS = _INPUT_REDIRECTS | _OUTPUT_REDIRECTS
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_MAX_DEPTH = 4
_KEYWORDS = frozenset({"!", "{", "}", "then", "do", "else", "elif", "if", "while", "until"})
# Compound commands: a pipe or substitution anywhere inside one belongs to the whole construct.
_OPENERS = frozenset({"for", "select", "while", "until", "if", "case", "{"})
_CLOSERS = frozenset({"done", "fi", "esac", "}"})
_HEREDOC_PREFIX = "__papita_heredoc_"
_HEREDOC_MARK = re.compile(r"__papita_heredoc_\d+__")
_ARITHMETIC = re.compile(r"\$?\(\(")
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "ash", "fish"})
_INTERPRETER = re.compile(r"(?:ba|z|da|k|a|fi)?sh|python[\d.]*|node(?:js)?|perl|ruby|php|pwsh|deno|bun|lua")
# Wrappers that run another command, with the options that take a value.
_WRAPPERS: dict[str, frozenset[str]] = {
    "sudo": frozenset({"-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-T", "-U", "-R"}),
    "doas": frozenset({"-u", "-C"}),
    "command": frozenset(),
    "builtin": frozenset(),
    "env": frozenset({"-u", "-C", "-P", "--unset", "--chdir"}),
    "exec": frozenset({"-a"}),
    "nohup": frozenset(),
    "time": frozenset({"-f", "-o", "--format", "--output"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "timeout": frozenset({"-s", "-k", "--signal", "--kill-after"}),
    "stdbuf": frozenset({"-i", "-o", "-e", "--input", "--output", "--error"}),
    "xargs": frozenset(
        {"-n", "-I", "-L", "-P", "-d", "-E", "-s", "-a", "--max-args", "--max-lines", "--max-procs",
         "--delimiter", "--eof", "--max-chars", "--arg-file"}
    ),
}  # fmt: skip
_GIT_VALUE_OPTIONS = frozenset(
    {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env", "--super-prefix"}
)
# Verbs that never put a file's content in front of the agent (writes and metadata only).
_META_VERBS = frozenset(
    {
        "ls", "rm", "touch", "chmod", "chown", "chgrp", "mkdir", "rmdir", "unlink", "stat", "test",
        "[", "[[", "echo", "printf", "tee", "file", "basename", "dirname", "realpath", "true",
        "ssh-add", "ssh-keygen", "shred",
    }
)  # fmt: skip
# Metadata verbs that print nothing about their operands, so naming a secret there feeds nothing.
_SILENT_VERBS = frozenset(
    {
        "rm", "touch", "chmod", "chown", "chgrp", "mkdir", "rmdir", "unlink", "test", "[", "[[", "true",
        "shred", "ssh-add", "ssh-keygen",
    }
)  # fmt: skip
_GIT_META = frozenset({"check-ignore", "status", "ls-files", "rm"})
_FIND_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
_COMPOSE_VALUE_OPTIONS = frozenset(
    {"-f", "--file", "-p", "--project-name", "--env-file", "--profile", "--project-directory", "--ansi",
     "--parallel", "--progress"}
)  # fmt: skip
_UV_RUN_VALUE_OPTIONS = frozenset(
    {"--env-file", "--with", "--with-requirements", "--with-editable", "--python", "-p", "--package",
     "--directory", "--project", "--extra", "--group", "--index", "--index-url", "--extra-index-url", "-w"}
)  # fmt: skip
_NPX_VALUE_OPTIONS = frozenset(
    {"-p", "--package", "-w", "--workspace", "--prefix", "--cache", "--userconfig"}
)
# Package and environment runners: (subcommands that run a command, or None when the runner itself
# does, options that take a value).
_RUNNERS: dict[str, tuple[frozenset[str] | None, frozenset[str]]] = {
    "uv": (frozenset({"run"}), _UV_RUN_VALUE_OPTIONS),
    "uvx": (None, _UV_RUN_VALUE_OPTIONS | {"--from"}),
    "poetry": (frozenset({"run"}), frozenset({"-C", "--directory", "-P", "--project"})),
    "pipenv": (frozenset({"run"}), frozenset()),
    "hatch": (
        frozenset({"run"}),
        frozenset({"-e", "--env", "-p", "--project", "--data-dir", "--cache-dir", "--config"}),
    ),
    "pdm": (frozenset({"run"}), frozenset({"-p", "--project", "--venv"})),
    "rye": (frozenset({"run"}), frozenset({"--pyproject"})),
    "pnpm": (
        frozenset({"exec", "dlx"}),
        frozenset(
            {"-C", "--dir", "-F", "--filter", "--workspace-dir", "--package", "--reporter", "--loglevel"}
        ),
    ),
    "pnpx": (None, frozenset({"--package"})),
    "npx": (None, _NPX_VALUE_OPTIONS),
    "npm": (frozenset({"exec", "x"}), _NPX_VALUE_OPTIONS),
    "yarn": (frozenset({"exec", "dlx"}), frozenset({"-p", "--package", "--cwd"})),
    "bunx": (None, frozenset({"-p", "--package"})),
    "bun": (frozenset({"x"}), frozenset({"--cwd", "-p", "--package"})),
}
# Runners that also run a binary named directly (``yarn node -e ...``).
_BARE_RUNNERS = frozenset({"yarn", "pnpm", "bun"})
_CONTAINER_TOOLS = frozenset({"docker", "podman", "docker-compose", "podman-compose"})
_DOCKER_GLOBAL_VALUE_OPTIONS = frozenset(
    {
        "-c",
        "--context",
        "-H",
        "--host",
        "--config",
        "-l",
        "--log-level",
        "--tlscacert",
        "--tlscert",
        "--tlskey",
    }
)
# Options of ``docker``/``compose`` ``exec`` and ``run`` that take a value (short ones also in clusters).
_CONTAINER_VALUE_SHORTS = "acehlmpuvw"
_CONTAINER_VALUE_OPTIONS = frozenset(
    {"--env", "--env-file", "--env-from-file", "--user", "--workdir", "--name", "--volume", "--entrypoint",
     "--publish", "--label", "--label-file", "--network", "--net", "--network-alias", "--mount", "--platform",
     "--hostname", "--domainname", "--add-host", "--memory", "--memory-swap", "--restart", "--pull",
     "--group-add", "--cap-add", "--cap-drop", "--device", "--dns", "--gpus", "--ipc", "--log-driver",
     "--log-opt", "--pid", "--runtime", "--security-opt", "--shm-size", "--stop-signal", "--stop-timeout",
     "--tmpfs", "--ulimit", "--userns", "--uts", "--volumes-from", "--expose", "--link", "--cidfile",
     "--attach", "--cpus", "--cpu-shares", "--detach-keys", "--index", "--cgroupns", "--health-cmd",
     "--isolation", "--ip", "--ip6", "--mac-address", "--annotation"}
)  # fmt: skip
# Search and edit tools: (short options with a value, long options with a value, short/long options whose
# value is the pattern or program, options that read the pattern or program from a file).
_SEARCH_SPECS: dict[str, tuple[str, frozenset[str], frozenset[str], frozenset[str]]] = {
    "grep": (
        "efmABCdD",
        frozenset(
            {"--regexp", "--file", "--max-count", "--after-context", "--before-context", "--context",
             "--directories", "--devices", "--include", "--exclude", "--exclude-dir", "--exclude-from",
             "--label", "--binary-files", "--group-separator"}
        ),
        frozenset({"-e", "--regexp"}),
        frozenset({"-f", "--file"}),
    ),
    "rg": (
        "efgtTmABCjMrEd",
        frozenset(
            {"--regexp", "--file", "--glob", "--iglob", "--type", "--type-not", "--type-add", "--type-clear",
             "--max-count", "--after-context", "--before-context", "--context", "--threads", "--max-columns",
             "--replace", "--encoding", "--max-depth", "--max-filesize", "--color", "--colors", "--sort",
             "--sortr", "--pre", "--pre-glob", "--ignore-file", "--context-separator", "--path-separator",
             "--field-context-separator", "--field-match-separator", "--engine", "--dfa-size-limit",
             "--regex-size-limit"}
        ),
        frozenset({"-e", "--regexp"}),
        frozenset({"-f", "--file"}),
    ),
    "ag": (
        "ABCGgmpW",
        frozenset(
            {"--after", "--before", "--context", "--file-search-regex", "--ignore", "--ignore-dir",
             "--max-count", "--pager", "--path-to-ignore", "--depth", "--width"}
        ),
        frozenset({"-g"}),
        frozenset(),
    ),
    "git-grep": (
        "efABCm",
        frozenset(
            {"--max-depth", "--threads", "--context", "--after-context", "--before-context", "--max-count"}
        ),
        frozenset({"-e"}),
        frozenset({"-f"}),
    ),
    "sed": (
        "efl",
        frozenset({"--expression", "--file", "--line-length"}),
        frozenset({"-e", "--expression"}),
        frozenset({"-f", "--file"}),
    ),
    "awk": (
        "fvFeilE",
        frozenset({"--file", "--assign", "--field-separator", "--source", "--include", "--load"}),
        frozenset({"-e", "--source"}),
        frozenset({"-f", "--file", "-E"}),
    ),
}  # fmt: skip
_PROGRAM_TOOLS = frozenset({"sed", "awk", "gawk", "mawk", "nawk"})
# Environment variables that hold paths or settings, never credentials.
_PLAIN_ENV_VARS = frozenset(
    {
        "PATH", "HOME", "SHELL", "PWD", "OLDPWD", "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "TERM", "USER",
        "LOGNAME", "TMPDIR", "TMP", "TEMP", "EDITOR", "VISUAL", "PAGER", "PYTHONPATH", "VIRTUAL_ENV",
        "NODE_ENV", "CI", "SHLVL", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
        "XDG_RUNTIME_DIR", "CLAUDE_PROJECT_DIR", "GITHUB_WORKSPACE", "RUNNER_TEMP",
    }
)  # fmt: skip
_DYNAMIC_REF = re.compile(r"\$(?:\{?([A-Za-z_][A-Za-z0-9_]*)|\{?[0-9@*#])")
_URL = re.compile(r"[A-Za-z][\w+.-]*://")
_JS_ENV_ACCESSOR = re.compile(r"(?:process|import\.meta|Deno|Bun)\.env")
_KUBECTL_VALUE_OPTIONS = frozenset(
    {"-n", "--namespace", "--context", "--cluster", "--user", "--kubeconfig", "-s", "--server", "--as",
     "--as-group", "--token", "--request-timeout", "-l", "--selector", "--field-selector", "-L",
     "--label-columns", "--sort-by", "--chunk-size", "-f", "--filename", "-k", "--kustomize", "--template",
     "-o", "--output", "--cache-dir", "--certificate-authority", "--client-certificate", "--client-key",
     "--tls-server-name", "-v", "--v", "--subresource"}
)  # fmt: skip
_SECRET_RESOURCE = re.compile(r"secrets?(?:\.v1)?\.?", re.IGNORECASE)
_SECRET_FORMATS = ("yaml", "json", "jsonpath", "go-template", "template", "custom-columns")
_COMPOSE_NAME_LISTS = frozenset({"--services", "--volumes", "--profiles", "--images", "--networks"})
_TREE_WALK_LIMIT = 2000
_TREE_SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build"})
# Tools that load an --env-file into a process without printing it.
_ENV_FILE_CONSUMERS = frozenset({"docker", "podman", "docker-compose", "podman-compose", "uv"})
# Verbs that print or copy the files they are given; asked when the files are picked at run time.
_CONTENT_VERBS = frozenset(
    {
        "cat", "tac", "head", "tail", "less", "more", "nl", "od", "xxd", "hexdump", "strings", "base64",
        "base32", "grep", "egrep", "fgrep", "rg", "ag", "ack", "awk", "gawk", "sed", "cut", "sort", "uniq",
        "paste", "diff", "cmp", "jq", "yq", "bat", "column", "fold", "pr", "rev", "iconv", "zcat", "cp",
        "tar", "zip", "curl", "scp", "rsync", "openssl", "gpg", "dd", "view", "vim", "vi", "nano",
    }
)  # fmt: skip
_RG_UNRESTRICTED = frozenset({"--hidden", "--unrestricted", "-.", "--no-ignore", "--no-ignore-vcs", "-u"})
_CODE_OPTIONS = frozenset({"--eval", "--print", "--command", "-command", "-Command", "--exec"})
_CODE_WORD = re.compile(r"[\w.~/*?@%+-]+")
_ENV_API = re.compile(
    r"\b(?:environ|getenv|process\.env|Deno\.env|Bun\.env)\b|\bENV\s*[\[.{]|[%$]ENV\b|\$_(?:ENV|SERVER)\b"
)
_ANSI_C = re.compile(r"\$'((?:[^'\\]|\\.)*)'", re.DOTALL)
_ANSI_ESCAPE = re.compile(
    r"\\(x[0-9A-Fa-f]{1,2}|u[0-9A-Fa-f]{1,4}|U[0-9A-Fa-f]{1,8}|[0-7]{1,3}|c.|.)", re.DOTALL
)
_ANSI_SIMPLE = {
    "a": "\a",
    "b": "\b",
    "e": "\x1b",
    "E": "\x1b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
}
_BRACE_RANGE = re.compile(r"(-?\d+|[A-Za-z])\.\.(-?\d+|[A-Za-z])(?:\.\.(-?\d+))?")
_BRACE_LIMIT = 64
_VAR_REF = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
_DECLARERS = frozenset({"export", "declare", "typeset", "local", "readonly"})
_DOWNLOAD_EXEC = re.compile(
    r"(?:^|[\s;&|(\"'])(?:\S*/)?(?:(?:ba|z|da|k|a|fi)?sh|eval|source|\.|python[\d.]*|node|perl|ruby|php)"
    r"(?:\s[^;&|\n]*?)?(?:\$\(|`|<\()\s*(?:\S*/)?(?:curl|wget)\b"
)
_PROCESS_SUB_DOWNLOAD = re.compile(r"<\(\s*(?:\S*/)?(?:curl|wget)\b")
_SECRET_VAR = re.compile(
    r"\$\{?[A-Za-z0-9_]*(SECRET|TOKEN|PASSWORD|PASSWD|PRIVATE|CREDENTIAL|API_?KEY|DSN|DATABASE_URL"
    r"|(?<![A-Za-z0-9])(?:PAT|AUTH)(?![A-Za-z0-9]))",
    re.IGNORECASE,
)
_DENY_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bkubectl\b.*\bconfig\s+view\b.*--raw"), "prints cluster credentials"),
    (
        re.compile(
            r"\bkubectl\b.*\bget\s+secrets?\b.*(?:(?:-o|--output)\s*=?\s*"
            r"(?:yaml|json|jsonpath|go-template|template|custom-columns)|--template\b)"
        ),
        "prints Kubernetes secret data",
    ),
    (re.compile(r"\bgh\s+auth\s+token\b"), "prints a GitHub token"),
    (re.compile(r"\bgh\s+auth\s+status\b.*\s(-t|--show-token)\b"), "prints a GitHub token"),
    (re.compile(r"\bgit\s+credential(-[\w-]+)?\s+(fill|get)\b"), "prints stored git credentials"),
    (re.compile(r"\baws\s+configure\s+(get|export-credentials)\b"), "prints cloud credentials"),
    (re.compile(r"\baws\s+secretsmanager\s+get-secret-value\b"), "prints a stored secret"),
    (re.compile(r"\baws\s+ssm\s+get-parameters?\b.*--with-decryption"), "prints a stored secret"),
    (re.compile(r"\b(vault\s+(kv\s+get|read)|op\s+(read|item\s+get))\b"), "prints a stored secret"),
    (re.compile(r"\bsecurity\s+find-(generic|internet)-password\b.*\s-w\b"), "prints a keychain secret"),
)
# Matched from the start of each normalised command, so prose that mentions them is not blocked.
_SEGMENT_DENY_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(?:terraform|tofu)(?:\s+-\S+)*\s+(?:state\s+pull|output)\b"),
        "prints infrastructure state",
    ),
    (re.compile(r"helm\s(?:.*\s)?get\s+(?:values|all)\b"), "prints release values"),
)
_ASK_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bgit\s+(commit|push|tag|merge|rebase|cherry-pick|revert|am)\b"), "changes git history"),
    (
        re.compile(r"\bgit\s+(reset\s+--hard|clean\s+-[a-z]*f|branch\s+-D|filter-(repo|branch))"),
        "discards work",
    ),
    (re.compile(r"\bgit\s+config\b.*\bcore\.hookspath\s+\S", re.IGNORECASE), "changes where git hooks run"),
    (
        re.compile(
            r"\bgh\s+(?:pr\s+(?:create|merge|close|edit|review|comment|reopen|ready|lock|unlock)\b"
            r"|issue\s+(?:create|close|edit|comment|reopen|delete|transfer|lock|unlock|pin|unpin|develop)\b"
            r"|release\s+(?:create|edit|delete|upload|delete-asset)\b"
            r"|repo\s+(?:create|delete|edit|rename|archive|unarchive|fork|sync|set-default"
            r"|deploy-key\s+(?:add|delete))\b"
            r"|workflow\s+(?:run|enable|disable)\b|run\s+(?:rerun|cancel|delete)\b"
            r"|(?:secret|variable)\s+(?:set|delete|remove)\b|label\s+(?:create|edit|delete|clone)\b"
            r"|gist\s+(?:create|edit|delete)\b|cache\s+delete\b)"
        ),
        "writes to GitHub",
    ),
    (re.compile(r"\bhelm\s+(install|upgrade|uninstall|rollback|delete)\b"), "changes a cluster release"),
    (
        re.compile(r"\bhelm\s(?:.*\s)?get\s+(?:manifest|hooks)\b"),
        "prints rendered release manifests, which can hold secrets",
    ),
    (
        re.compile(
            r"\bkubectl\b.*(?<![\w=./:-])(apply|create|delete|patch|edit|replace|scale|drain|cordon|uncordon|"
            r"label|annotate|exec|cp|set|rollout\s+(restart|undo|pause|resume))(?![\w=./:-])"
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
    (re.compile(r"(^|[;&|]\s*)(ssh|scp|sftp|mosh)(\s|$)"), "connects to a remote host"),
    (re.compile(r"^rsync\b.*(\s(-e|--rsh)(\s|=)|\s[\w.@-]+:)"), "connects to a remote host"),
)  # fmt: skip


class _UnparseableError(Exception):
    """The command cannot be analysed statically; ``reason`` completes "this command ..."."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class _Segment:
    """One simple command after wrappers, assignments and git globals are stripped.

    ``code`` holds inline program text given to an interpreter (``python3 -c``, a here-string,
    a here-document or ``echo ... |``); it is scanned for secret paths and environment APIs, not
    parsed. ``stdin`` holds here-document bodies (data unless a shell or interpreter reads them)
    and ``expands`` the unquoted ones, whose ``$VARS`` the shell expands. ``group`` numbers the
    top-level list element (pipeline or compound command) the segment belongs to.
    """

    words: tuple[str, ...]
    reads: tuple[str, ...] = ()
    piped: bool = False
    dynamic: bool = False
    git_config: tuple[str, ...] = ()
    assigns: tuple[str, ...] = ()
    code: tuple[str, ...] = ()
    stdin: tuple[str, ...] = ()
    expands: tuple[str, ...] = ()
    group: int = 0


def _ansi_c_char(match: re.Match[str]) -> str:
    code = match.group(1)
    if code[0] in "xuU" and len(code) == 1:
        return "\\" + code
    if code[0] in "xuU":
        return chr(min(int(code[1:], 16), 0x10FFFF))
    if code[0].isdigit():
        return chr(int(code, 8))
    if code[0] == "c" and len(code) > 1:
        return chr(ord(code[1]) & 0x1F)
    return _ANSI_SIMPLE.get(code, code)


def _decode_ansi_c(text: str) -> str:
    """Rewrite bash ``$'...'`` strings as the plain single-quoted text they expand to."""
    return _ANSI_C.sub(lambda m: shlex.quote(_ANSI_ESCAPE.sub(_ansi_c_char, m.group(1))), text)


def _brace_options(inner: str) -> list[str] | None:
    """Alternatives of one ``{...}`` body (``None`` when bash would leave it literal)."""
    parts, depth, start = [], 0, 0
    for index, char in enumerate(inner):
        depth += {"{": 1, "}": -1}.get(char, 0)
        if char == "," and depth == 0:
            parts.append(inner[start:index])
            start = index + 1
    if parts:
        return [*parts, inner[start:]]
    match = _BRACE_RANGE.fullmatch(inner)
    if match is None:
        return None
    first, last, step = match.group(1), match.group(2), abs(int(match.group(3) or 1)) or 1
    numeric = first.lstrip("-").isdigit() and last.lstrip("-").isdigit()
    if not numeric and (first.lstrip("-").isdigit() or last.lstrip("-").isdigit()):
        return None
    low, high = (int(first), int(last)) if numeric else (ord(first), ord(last))
    values = range(low, high + 1, step) if low <= high else range(low, high - 1, -step)
    if len(values) > _BRACE_LIMIT:
        return ["*"]
    return [str(value) if numeric else chr(value) for value in values]


def _brace_span(word: str) -> tuple[int, int, list[str]] | None:
    for start, char in enumerate(word):
        if char != "{" or word[start - 1 : start] == "$":
            continue
        depth = 0
        for index in range(start, len(word)):
            depth += {"{": 1, "}": -1}.get(word[index], 0)
            if depth == 0:
                options = _brace_options(word[start + 1 : index])
                if options is not None:
                    return start, index, options
                break
    return None


def _brace_expand(word: str) -> list[str]:
    """Every word bash brace expansion could produce from ``word``; past the cap, one glob instead."""
    pending, done = [word], []
    while pending:
        current = pending.pop()
        span = _brace_span(current)
        if span is None:
            done.append(current)
            continue
        start, end, options = span
        pending.extend(current[:start] + option + current[end + 1 :] for option in options)
        if len(pending) + len(done) > _BRACE_LIMIT:
            return [_brace_glob(word)]
    return done


def _brace_glob(word: str) -> str:
    """``word`` with every brace group replaced by ``*`` (``case{1..900}.json`` → ``case*.json``)."""
    for _ in range(_BRACE_LIMIT):
        span = _brace_span(word)
        if span is None:
            break
        word = word[: span[0]] + "*" + word[span[1] + 1 :]
    return word


def _is_punct(token: str) -> bool:
    return bool(token) and set(token) <= _PUNCT_SET


def _requote(word: str) -> str:
    if word and not any(char.isspace() or char in "'\"\\" or char in _PUNCT_SET for char in word):
        return word
    return shlex.quote(word)


class _SubstitutionJoiner:
    """Rejoins unquoted ``$(...)`` and backtick substitutions, which shlex splits apart, into one word."""

    def __init__(self) -> None:
        self.out: list[str] = []
        self.punct = ""
        self.buffer: list[str] = []
        self.closers: list[str] = []

    def join(self, tokens: Iterable[str]) -> list[str]:
        for token in tokens:
            if not _is_punct(token):
                if self.closers:
                    self.buffer.append(" " + _requote(token))
                else:
                    self._flush()
                    self.out.append(token)
                continue
            for char in token:
                if self.closers:
                    self._inside(char)
                else:
                    self._outside(char)
        if self.closers:
            self.out.append("".join(self.buffer))
        self._flush()
        return self.out

    def _flush(self) -> None:
        if self.punct:
            self.out.append(self.punct)
            self.punct = ""

    def _after_word(self, suffix: str) -> bool:
        return bool(self.out) and not _is_punct(self.out[-1]) and self.out[-1].endswith(suffix)

    def _outside(self, char: str) -> None:
        if char == "(" and not self.punct and self._after_word("$"):
            self.buffer, self.closers = [self.out.pop(), "("], [")"]
        elif char == "`":
            self._flush()
            self.buffer, self.closers = ["`"], ["`"]
        else:
            self.punct += char

    def _inside(self, char: str) -> None:
        self.buffer.append(char)
        if char == self.closers[-1]:
            self.closers.pop()
        elif char in "(`":
            self.closers.append(")" if char == "(" else "`")
        if self.closers:
            return
        word = "".join(self.buffer)
        if word.startswith("`") and self._after_word("="):
            self.out[-1] += word
        else:
            self.out.append(word)


def _tokens(text: str) -> list[str]:
    lexer = shlex.shlex(text, posix=True, punctuation_chars=_PUNCT)
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError:
        tokens = re.findall(r"[();<>|&\n`]+|[^\s();<>|&`]+", text.replace('"', " ").replace("'", " "))
    return _SubstitutionJoiner().join(tokens)


def _is_separator(token: str) -> bool:
    return _is_punct(token) and token not in _REDIRECTS


def _substitutions(word: str) -> Iterator[str]:
    """Inner commands of ``$(...)`` and backticks inside one word (arithmetic ``$((...))`` skipped)."""
    outside: list[str] = []
    index = 0
    start = word.find("$(")
    while start != -1:
        outside.append(word[index:start])
        depth, end = 0, start + 1
        while end < len(word):
            depth += {"(": 1, ")": -1}.get(word[end], 0)
            if depth == 0:
                break
            end += 1
        if not word.startswith("$((", start):
            yield word[start + 2 : end]
        index = end + 1
        start = word.find("$(", index)
    outside.append(word[index:])
    yield from "".join(outside).split("`")[1::2]


def _skip_quoted(text: str, index: int, quote: str) -> int:
    """Index just past the quote that closes the one at ``index`` (the end of ``text`` if none)."""
    position = index + 1
    while position < len(text):
        if text[position] == quote:
            return position + 1
        position += 2 if quote == '"' and text[position] == "\\" else 1
    return len(text)


def _heredoc_word(text: str, index: int) -> tuple[str, bool, int]:
    """The delimiter of a here-document starting at ``index``: (word, quoted, end index)."""
    while index < len(text) and text[index] in " \t":
        index += 1
    start = index
    while index < len(text) and not text[index].isspace() and text[index] not in ";&|<>()":
        if text[index] in "'\"":
            index = _skip_quoted(text, index, text[index])
        else:
            index += 2 if text[index] == "\\" else 1
    raw = text[start:index]
    try:
        word = "".join(shlex.split(raw)) if any(char in raw for char in "'\"\\") else raw
    except ValueError as exc:
        raise _UnparseableError("this command has a here-document delimiter it cannot read") from exc
    return word, raw != word, index


def _read_heredoc(text: str, index: int, delimiter: str, strip_tabs: bool) -> tuple[str, int]:
    """Body of a here-document whose first line starts at ``index``, and the index after its end line."""
    lines: list[str] = []
    while index < len(text):
        end = text.find("\n", index)
        end = len(text) if end == -1 else end
        line = text[index:end].rstrip("\r")
        index = end + 1
        line = line.lstrip("\t") if strip_tabs else line
        if line == delimiter:
            return "\n".join(lines), index
        lines.append(line)
    raise _UnparseableError("this command has a here-document without its end line")


def _extract_heredocs(text: str, docs: dict[str, tuple[str, bool]]) -> str:
    """Move here-document bodies into ``docs`` (marker → body, quoted), leaving a marker word in place.

    Quotes, ``$(...)``, backticks, arithmetic and comments are tracked so ``<<`` inside them is not
    taken for a here-document; an unterminated one is unparseable rather than silently data.
    """
    return text if "<<" not in text else _HeredocScanner(text, docs).run()


class _HeredocScanner:
    """State for :func:`_extract_heredocs`; ``stack`` holds the closers of open quotes and substitutions."""

    def __init__(self, text: str, docs: dict[str, tuple[str, bool]]) -> None:
        self.text, self.docs = text, docs
        self.out: list[str] = []
        self.pending: list[tuple[str, str, bool]] = []
        self.stack: list[str] = []
        self.index = 0
        self.word_start = True

    def run(self) -> str:
        while self.index < len(self.text):
            char = self.text[self.index]
            if char == "\\":
                self._emit(self.index + 2, word_start=False)
            elif self.stack and self.stack[-1] == '"':
                self._double_quoted(char)
            elif not (self._quoted_or_comment(char) or self._redirect() or self._bodies(char)):
                self._plain(char)
        if self.pending:
            raise _UnparseableError("this command has a here-document without its end line")
        return "".join(self.out)

    def _emit(self, end: int, *, word_start: bool) -> None:
        self.out.append(self.text[self.index : end])
        self.index, self.word_start = end, word_start

    def _double_quoted(self, char: str) -> None:
        if char == '"':
            self.stack.pop()
        elif self.text.startswith("$(", self.index) and not self.text.startswith("$((", self.index):
            self.stack.append(")")
            self._emit(self.index + 2, word_start=True)
            return
        elif char == "`":
            self.stack.append("`")
        self._emit(self.index + 1, word_start=False)

    def _quoted_or_comment(self, char: str) -> bool:
        text, index = self.text, self.index
        arithmetic = _ARITHMETIC.match(text, index)
        if arithmetic and (char == "$" or self.word_start):
            self._emit(_arithmetic_end(text, arithmetic.end() - 2), word_start=False)
        elif char == "'":
            self._emit(_skip_quoted(text, index, "'"), word_start=False)
        elif char == '"':
            self.stack.append('"')
            self._emit(index + 1, word_start=False)
        elif char == "#" and self.word_start:
            end = text.find("\n", index)
            self._emit(len(text) if end == -1 else end, word_start=False)
        else:
            return False
        return True

    def _redirect(self) -> bool:
        text, index = self.text, self.index
        if text.startswith("<<<", index):
            self._emit(index + 3, word_start=True)
            return True
        if not text.startswith("<<", index):
            return False
        strip_tabs = text.startswith("<<-", index)
        delimiter, quoted, end = _heredoc_word(text, index + 2 + strip_tabs)
        if not delimiter:
            raise _UnparseableError("this command has a here-document without a delimiter")
        marker = f"{_HEREDOC_PREFIX}{len(self.docs)}__"
        self.docs[marker] = ("", quoted)
        self.pending.append((marker, delimiter, strip_tabs))
        self.out.append(f" {marker} ")
        self.index, self.word_start = end, False
        return True

    def _bodies(self, char: str) -> bool:
        if char != "\n" or not self.pending:
            return False
        self._emit(self.index + 1, word_start=True)
        for marker, delimiter, strip_tabs in self.pending:
            body, self.index = _read_heredoc(self.text, self.index, delimiter, strip_tabs)
            self.docs[marker] = (body, self.docs[marker][1])
        self.pending = []
        return True

    def _plain(self, char: str) -> None:
        if char == "(":
            self.stack.append(")")
        elif char in ")`" and self.stack and self.stack[-1] == char:
            self.stack.pop()
        elif char == "`":
            self.stack.append("`")
        self._emit(self.index + 1, word_start=char in " \t\n;&|()`<>")


def _arithmetic_end(text: str, index: int) -> int:
    """Index just past the parenthesis that closes the one at ``index``."""
    depth = 0
    for position in range(index, len(text)):
        depth += {"(": 1, ")": -1}.get(text[position], 0)
        if depth == 0:
            return position + 1
    return len(text)


def _marked_bodies(text: str, docs: Mapping[str, tuple[str, bool]]) -> list[str]:
    return [docs[marker][0] for marker in _HEREDOC_MARK.findall(text) if marker in docs]


def parse_command(
    text: str, depth: int = 0, docs: dict[str, tuple[str, bool]] | None = None
) -> list[_Segment]:
    """Split a shell command into normalised simple commands (recursing into ``sh -c`` and ``eval``).

    ``docs`` collects here-document bodies (see :func:`_extract_heredocs`) across nesting levels.
    """
    if depth > _MAX_DEPTH:
        raise _UnparseableError("this command nests shells too deeply to check")
    docs = {} if docs is None else docs
    tokens = _tokens(_decode_ansi_c(_extract_heredocs(text, docs).replace("\\\n", "")))
    main: list[_Segment] = []
    extra: list[_Segment] = []
    words: list[str] = []
    piped = False
    group = nesting = 0
    for token in [*tokens, ";"]:
        if not _is_separator(token):
            words.append(token)
            continue
        if words:
            if words[0] in _OPENERS:
                nesting += 1
            elif words[0] in _CLOSERS and nesting:
                nesting -= 1
            segment, nested = _normalise(words, piped, depth, docs)
            if segment is not None:
                main.append(replace(segment, group=group))
            for word in words:
                for inner in _substitutions(word) if ("$(" in word or "`" in word) else ():
                    nested.extend(parse_command(inner, depth + 1, docs))
            extra.extend(replace(item, group=group) for item in nested)
        words = []
        nesting = max(0, nesting + token.count("(") - token.count(")"))
        piped = "|" in token and "||" not in token
        if not piped and not nesting:
            group += 1
    _feed_piped_literals(main, extra, depth, docs)
    return [*main, *extra]


def _echoed_text(words: Sequence[str]) -> str:
    args = list(words[1:])
    while words[0] == "echo" and args and args[0] in {"-n", "-e", "-E", "-ne", "-en"}:
        args.pop(0)
    return " ".join(args).replace("\\n", "\n")


def _feed_piped_literals(
    main: list[_Segment], extra: list[_Segment], depth: int, docs: dict[str, tuple[str, bool]]
) -> None:
    """``echo TEXT | sh`` or ``cat <<EOF | sh`` runs TEXT, and ``| python3`` runs it as code: check it."""
    for index in range(1, len(main)):
        segment, source = main[index], main[index - 1]
        if not segment.piped:
            continue
        if source.words[0] in {"echo", "printf"}:
            literal = _echoed_text(source.words)
        elif source.words[0] == "cat" and source.stdin and set(source.words[1:]) <= {"-"}:
            literal = "\n".join(source.stdin)
        else:
            continue
        head = segment.words[0]
        if head in _SHELLS:
            extra.extend(
                replace(item, group=segment.group) for item in parse_command(literal, depth + 1, docs)
            )
        elif _INTERPRETER.fullmatch(head):
            main[index] = replace(segment, code=(*segment.code, literal))


def _strip_options(head: str, args: list[str]) -> list[str]:
    """Drop a wrapper's options and return the wrapped command (``env -S`` strings are split)."""
    with_value = _WRAPPERS[head]
    split: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--":
            index += 1
            break
        if head == "env" and arg == "-":
            index += 1
            continue
        if not arg.startswith("-") or arg == "-":
            break
        if head == "env" and arg in {"-S", "--split-string"} and index + 1 < len(args):
            split = _tokens(args[index + 1])
            index += 2
            continue
        if head == "env" and arg.startswith("--split-string="):
            split = _tokens(arg.split("=", 1)[1])
        index += 2 if arg in with_value else 1
    rest = args[index:]
    if head == "timeout" and rest:
        rest = rest[1:]
    return [*split, *rest]


def _strip_git_globals(args: list[str]) -> tuple[list[str], list[str]]:
    configs: list[str] = []
    index = 0
    while index < len(args) and args[index].startswith("-"):
        arg = args[index]
        name, has_value, value = arg.partition("=")
        if name in _GIT_VALUE_OPTIONS and not has_value:
            if arg in {"-c", "--config-env"} and index + 1 < len(args):
                configs.append(args[index + 1])
            index += 2
            continue
        if has_value and name == "--config-env":
            configs.append(value)
        index += 1
    return args[index:], configs


def _shell_command_string(args: list[str]) -> str | None:
    """The command string passed to ``sh -c`` (``None`` when the shell runs a file or stdin)."""
    has_c = False
    index = 0
    while index < len(args) and args[index].startswith(("-", "+")) and args[index] != "--":
        arg = args[index]
        if arg in {"-o", "+o", "-O", "+O", "--rcfile", "--init-file"}:
            index += 2
            continue
        if not arg.startswith("--") and "c" in arg[1:]:
            has_c = True
        index += 1
    if index < len(args) and args[index] == "--":
        index += 1
    return args[index] if has_c and index < len(args) else None


def _split_redirects(
    raw: list[str], docs: Mapping[str, tuple[str, bool]]
) -> tuple[list[str], list[str], list[str], list[tuple[str, bool]]]:
    """Words, input-redirect targets, here-strings (``<<<``) and here-documents of one simple command."""
    words: list[str] = []
    reads: list[str] = []
    heres: list[str] = []
    bodies: list[tuple[str, bool]] = []
    index = 0
    while index < len(raw):
        part = raw[index]
        if part in docs:
            bodies.append(docs[part])
            index += 1
            continue
        if part in _REDIRECTS:
            if words and words[-1].isdigit() and len(words[-1]) <= 2:
                words.pop()
            if part in _INPUT_REDIRECTS and index + 1 < len(raw):
                reads.append(raw[index + 1])
                if part == "<<<":
                    heres.append(raw[index + 1])
            index += 2
            continue
        words.append(part)
        index += 1
    return words, reads, heres, bodies


def _normalise(
    raw: list[str], piped: bool, depth: int, docs: dict[str, tuple[str, bool]]
) -> tuple[_Segment | None, list[_Segment]]:
    """Strip assignments, wrappers and git globals; basename the command; recurse into shells."""
    words, reads, heres, bodies = _split_redirects(raw, docs)
    assigns: list[str] = []
    configs: list[str] = []
    code: list[str] = []
    nested = [
        segment
        for body, quoted in bodies
        if not quoted
        for inner in _substitutions(body)
        for segment in parse_command(inner, depth + 1, docs)
    ]
    dynamic = False
    heres = [*heres, *(body for body, _ in bodies)]
    for _ in range(32):
        while words and _ASSIGNMENT.match(words[0]):
            assigns.append(words.pop(0))
        if not words:
            break
        nested.extend(
            segment
            for body in _marked_bodies(words[0], docs)
            for segment in parse_command(body, depth + 1, docs)
        )
        head = PurePosixPath(words[0]).name or words[0]
        if words[0] in _KEYWORDS:
            words = words[1:]
            continue
        if head == "command" and any(arg in {"-v", "-V"} for arg in words[1:2]):
            words = [head, *words[1:]]
            break
        if head in _WRAPPERS:
            dynamic = dynamic or head == "xargs"
            words = _strip_options(head, words[1:])
            while head == "env" and words and _ASSIGNMENT.match(words[0]):
                assigns.append(words.pop(0))
            if head == "env" and not words:
                words = ["env"]
                break
            continue
        words, configs = _expand_command([head, *words[1:]], heres, nested, depth, docs)
        code = _interpreter_code(head, words, heres, docs)
        break
    else:
        raise _UnparseableError("this command stacks too many wrappers to check")
    stdin = tuple(body for body, _ in bodies)
    expands = tuple(body for body, quoted in bodies if not quoted)
    if not words:
        if not reads and not assigns and not bodies:
            return None, nested
        words = [""]
    segment = _Segment(
        tuple(words),
        tuple(reads),
        piped,
        dynamic,
        tuple(configs),
        tuple(assigns),
        tuple(code),
        stdin,
        expands,
    )
    return segment, nested


def _interpreter_code(
    head: str, words: Sequence[str], heres: Sequence[str], docs: Mapping[str, tuple[str, bool]]
) -> list[str]:
    """Program text a non-shell interpreter gets on its command line, as a here-string or here-document."""
    if not _INTERPRETER.fullmatch(head) or head in _SHELLS:
        return []
    code = [*_inline_code(words[1:]), *heres]
    return [*code, *_marked_bodies(" ".join(code), docs)]


def _inline_code(args: Sequence[str]) -> list[str]:
    """Program text passed on an interpreter's command line (``-c``, ``-e``, ``-p``, ``--eval``)."""
    code = [args[1]] if len(args) > 1 and args[0] == "eval" else []
    for index, arg in enumerate(args):
        name, has_value, value = arg.partition("=")
        if name in _CODE_OPTIONS and has_value:
            code.append(value)
        elif index + 1 < len(args) and (
            arg in _CODE_OPTIONS or (arg[:1] == "-" and arg[1:2] != "-" and arg[-1:] in set("ceEpr"))
        ):
            code.append(args[index + 1])
    return code


def _find_names_are_safe(args: Sequence[str]) -> bool:
    """True when ``find``'s name tests can only match files that are not secrets."""
    if any(arg in {"!", "-not", "-path", "-ipath", "-wholename", "-regex", "-iregex"} for arg in args):
        return False
    names = [args[i + 1] for i, arg in enumerate(args[:-1]) if arg in {"-name", "-iname"}]
    return bool(names) and not any(_pattern_may_match_secret(name) for name in names)


def _pattern_may_match_secret(pattern: str) -> bool:
    name = PurePosixPath(pattern).name
    return is_secret_path(pattern) or any(
        fnmatch.fnmatchcase(PurePosixPath(sample).name, name) for sample in _SECRET_SAMPLES
    )


def _runner_options(head: str, args: Sequence[str], index: int) -> tuple[int, str | None]:
    """Skip a runner's options from ``index``; also return a command line given to it as a string."""
    with_value = _RUNNERS[head][1]
    shell = None
    while index < len(args) and args[index].startswith("-") and args[index] != "-":
        arg = args[index]
        name, has_value, value = arg.partition("=")
        if arg == "--":
            return index + 1, shell
        if head in {"npx", "npm"} and name in {"-c", "--call"}:
            shell = value if has_value else (args[index + 1] if index + 1 < len(args) else "")
            index += 1 if has_value else 2
            continue
        if head == "pnpm" and arg in {"-c", "--shell-mode"}:
            shell = " ".join(args[index + 1 :])
        index += 2 if arg in with_value else 1
    return index, shell


def _runner_command(head: str, args: Sequence[str]) -> tuple[list[str], str | None]:
    """The command ``uv run``, ``poetry run``, ``npx``, ``pnpm exec`` and similar runners start."""
    subcommands = _RUNNERS[head][0]
    index, shell = _runner_options(head, args, 0)
    if subcommands is not None:
        if head == "uv" and list(args[index : index + 2]) == ["tool", "run"]:
            index += 1
        sub = args[index] if index < len(args) else ""
        if sub not in subcommands:
            bare = head in _BARE_RUNNERS and _INTERPRETER.fullmatch(sub) is not None
            return (list(args[index:]) if bare else []), None
        index, shell = _runner_options(head, args, index + 1)
    if shell is not None:
        return [], shell
    inner = list(args[index:])
    if head == "hatch" and inner and ":" in inner[0] and "/" not in inner[0]:
        inner[0] = inner[0].split(":", 1)[1]
        inner = inner if inner[0] else inner[1:]
    return inner, None


def _container_options(args: Sequence[str], index: int) -> tuple[int, str]:
    """Skip ``exec``/``run`` options from ``index``; return the next index and any ``--entrypoint``."""
    entrypoint = ""
    while index < len(args) and args[index].startswith("-") and args[index] != "-":
        arg = args[index]
        if arg == "--":
            return index + 1, entrypoint
        name, has_value, value = arg.partition("=")
        if arg.startswith("--"):
            takes_value = name in _CONTAINER_VALUE_OPTIONS and not has_value
            if name == "--entrypoint":
                entrypoint = value if has_value else (args[index + 1] if index + 1 < len(args) else "")
            index += 2 if takes_value else 1
            continue
        cluster = arg[1:]
        position = next((i for i, flag in enumerate(cluster) if flag in _CONTAINER_VALUE_SHORTS), None)
        index += 2 if position == len(cluster) - 1 else 1
    return index, entrypoint


def _container_command(head: str, args: Sequence[str]) -> list[str]:
    """The command ``docker exec``/``run`` and ``docker compose exec``/``run`` start in a container."""
    index = 0
    compose = head in {"docker-compose", "podman-compose"}
    if not compose:
        while index < len(args) and args[index].startswith("-"):
            index += 2 if args[index] in _DOCKER_GLOBAL_VALUE_OPTIONS else 1
        compose = args[index : index + 1] == ["compose"]
        index += 1 if compose or args[index : index + 1] == ["container"] else 0
    if compose:
        while index < len(args) and args[index].startswith("-"):
            index += 2 if args[index] in _COMPOSE_VALUE_OPTIONS else 1
    if args[index : index + 1] not in (["exec"], ["run"]):
        return []
    index, entrypoint = _container_options(args, index + 1)
    inner = list(args[index + 1 :])
    return [entrypoint, *inner] if entrypoint else inner


def _expand_command(
    words: list[str],
    heres: Sequence[str],
    nested: list[_Segment],
    depth: int,
    docs: dict[str, tuple[str, bool]],
) -> tuple[list[str], list[str]]:
    """Recurse into shells, ``eval``, here-strings, ``find -exec``, runners and containers.

    Git global options are dropped and their ``-c`` settings returned separately.
    """
    head = words[0]
    if head in _SHELLS or head == "eval":
        command = " ".join(words[1:]) if head == "eval" else _shell_command_string(words[1:])
        for text in [command, *_marked_bodies(command, docs)] if command is not None else heres:
            nested.extend(parse_command(text, depth + 1, docs))
        return ([head] if command is not None else words), []
    if head == "git":
        rest, configs = _strip_git_globals(words[1:])
        return [head, *rest], configs
    if head == "find":
        _expand_find(words, nested, depth, docs)
    elif head in _RUNNERS or head in _CONTAINER_TOOLS:
        if head in _RUNNERS:
            inner_words, shell = _runner_command(head, words[1:])
        else:
            inner_words, shell = _container_command(head, words[1:]), None
        if shell is not None:
            nested.extend(parse_command(shell, depth + 1, docs))
        if inner_words:
            inner, more = _normalise(inner_words, False, depth + 1, docs)
            nested.extend([inner, *more] if inner is not None else more)
    return words, []


def _expand_find(
    words: list[str], nested: list[_Segment], depth: int, docs: dict[str, tuple[str, bool]]
) -> None:
    for index, arg in enumerate(words):
        if arg in _FIND_EXEC and index + 1 < len(words):
            inner, more = _normalise(words[index + 1 :], False, depth + 1, docs)
            if inner is not None:
                nested.append(replace(inner, piped=False, dynamic=not _find_names_are_safe(words[1:index])))
            nested.extend(more)
            return


def _operand_candidates(word: str) -> list[str]:
    if word.startswith("-"):
        if "=" not in word:
            return []
        word = word.split("=", 1)[1]
    elif "=" in word:
        key, _, value = word.partition("=")
        if key == "of":
            return []
        word = value
    word = re.sub(r"^\$(?:HOME\b|\{HOME\})", "~", word.lstrip("<>@"))
    expanded = _brace_expand(word) if "{" in word and not any(ch.isspace() for ch in word) else [word]
    candidates = list(expanded)
    candidates.extend(item.rsplit(":", 1)[1] for item in expanded if ":" in item)
    return candidates


def _word_hits(word: str, base: Path | None) -> bool:
    for candidate in _operand_candidates(word):
        name = PurePosixPath(candidate).name
        # A file name with whitespace is far rarer than prose (commit messages), so prose is skipped.
        if not candidate or any(ch.isspace() for ch in name) or _JS_ENV_ACCESSOR.fullmatch(name):
            continue
        if (
            is_secret_path(candidate)
            or glob_may_match_secret(candidate, base)
            or resolves_to_secret(candidate, base)
        ):
            return True
    return False


def _code_reads_secret(code: str) -> bool:
    """Whether inline program text names a secret file (scanned as tokens, never executed)."""
    return any(
        not _JS_ENV_ACCESSOR.fullmatch(word) and (is_secret_path(word) or glob_may_match_secret(word))
        for word in _CODE_WORD.findall(code)
    )


def _assigned_values(segments: Sequence[_Segment]) -> dict[str, list[str]]:
    """Values the command gives each variable, including ``for NAME in WORDS`` loop words."""
    values: dict[str, list[str]] = {}
    for segment in segments:
        pairs = list(segment.assigns)
        words = segment.words
        if words[0] in _DECLARERS:
            pairs.extend(word for word in words[1:] if _ASSIGNMENT.match(word))
        if words[0] in {"for", "select"} and words[2:3] == ("in",) and _ASSIGNMENT.fullmatch(f"{words[1]}="):
            values.setdefault(words[1], []).extend(words[3:])
        for pair in pairs:
            name, _, value = pair.partition("=")
            values.setdefault(name, []).append(value)
    return values


def _substitute(word: str, chosen: Mapping[str, str]) -> str:
    def value(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        return chosen.get(name, match.group(0))

    return _VAR_REF.sub(value, word)


def _with_variables(segment: _Segment, values: Mapping[str, list[str]]) -> list[_Segment]:
    """``segment`` with ``$VAR``/``${VAR}`` replaced by each value the command assigns to VAR."""
    names = sorted(
        {a or b for word in (*segment.words, *segment.reads) for a, b in _VAR_REF.findall(word)} & set(values)
    )
    if not names:
        return [segment]
    variants = []
    for combo in islice(product(*(values[name] for name in names)), 16):
        chosen = {name: combo[position] for position, name in enumerate(names)}
        variants.append(
            replace(
                segment,
                words=tuple(_substitute(word, chosen) for word in segment.words),
                reads=tuple(_substitute(word, chosen) for word in segment.reads),
            )
        )
    return variants


def _copy_sources(args: Sequence[str]) -> list[str]:
    """``cp``/``mv`` operands that are read (the destination is a write)."""
    positional: list[str] = []
    has_target_option = False
    options_done = False
    for arg in args:
        if not options_done and arg == "--":
            options_done = True
        elif not options_done and arg.startswith("-"):
            has_target_option = has_target_option or arg in {"-t"} or arg.startswith("--target-directory")
        else:
            positional.append(arg)
    return positional if has_target_option else positional[:-1]


def _exempt_values(verb: str, args: Sequence[str]) -> set[int]:
    """Indexes of option values that name a credential the tool uses without printing it."""
    exempt = set()
    for index, arg in enumerate(args[:-1]):
        if (verb in {"ssh", "scp", "sftp"} and arg == "-i") or arg == "--kubeconfig":
            exempt.add(index + 1)
    if verb in _ENV_FILE_CONSUMERS and not {"env", "printenv"} & set(args):
        for index, arg in enumerate(args):
            if arg == "--env-file":
                exempt.add(index + 1)
            elif arg.startswith("--env-file="):
                exempt.add(index)
    return exempt


def _search_tool(verb: str, args: Sequence[str]) -> tuple[str, int] | None:
    """The ``_SEARCH_SPECS`` entry for a search or stream-edit command, and where its arguments start."""
    if verb in {"grep", "egrep", "fgrep"}:
        return "grep", 0
    if verb in {"rg", "ag"}:
        return verb, 0
    if verb == "git" and list(args[:1]) == ["grep"]:
        return "git-grep", 1
    if verb in _PROGRAM_TOOLS:
        return ("sed" if verb == "sed" else "awk"), 0
    return None


def _search_args(tool: str, args: Sequence[str]) -> tuple[set[int], list[int]]:
    """Indexes of the pattern (or sed/awk program) arguments and of the file operands."""
    value_shorts, value_longs, pattern_options, file_options = _SEARCH_SPECS[tool]
    patterns: set[int] = set()
    operands: list[int] = []
    explicit = options_done = False
    index = 0
    while index < len(args):
        arg = args[index]
        if options_done or not arg.startswith("-") or arg == "-":
            operands.append(index)
        elif arg == "--":
            options_done = True
        elif arg.startswith("--"):
            name, has_value, _ = arg.partition("=")
            takes_value = name in value_longs and not has_value
            if name in pattern_options:
                patterns.add(index + 1 if takes_value else index)
            explicit = explicit or name in pattern_options or name in file_options
            index += 1 if takes_value else 0
        elif tool == "sed" and arg == "-i" and index + 1 < len(args) and args[index + 1] == "":
            index += 1
        else:
            for position, flag in enumerate(arg[1:], start=1):
                if tool == "sed" and flag == "i":
                    break
                if flag in value_shorts:
                    attached = position < len(arg) - 1
                    if f"-{flag}" in pattern_options:
                        patterns.add(index if attached else index + 1)
                    explicit = explicit or f"-{flag}" in pattern_options or f"-{flag}" in file_options
                    index += 0 if attached else 1
                    break
        index += 1
    if not explicit and operands:
        patterns.add(operands.pop(0))
    return patterns, operands


def _segment_reads_secret(segment: _Segment, base: Path | None) -> bool:
    verb, args = segment.words[0], list(segment.words[1:])
    if verb in _META_VERBS or (verb == "git" and args and args[0] in _GIT_META):
        return False
    if verb == "find" and not any(arg in _FIND_EXEC for arg in args):
        return False
    if verb in {"cp", "mv"}:
        args = _copy_sources(args)
    exempt = _exempt_values(verb, args)
    tool = _search_tool(verb, args)
    if tool is not None:
        patterns, _ = _search_args(tool[0], args[tool[1] :])
        programs = [args[tool[1] + index] for index in patterns if tool[1] + index < len(args)]
        if tool[0] in {"sed", "awk"} and any(_code_reads_secret(program) for program in programs):
            return True
        exempt |= {tool[1] + index for index in patterns}
    operands = [verb, *(arg for index, arg in enumerate(args) if index not in exempt)]
    return any(_word_hits(word, base) for word in operands)


def _has_substitution(word: str) -> bool:
    return "$(" in word or "`" in word


def _mentioned_words(segment: _Segment) -> list[str]:
    """Words whose text the segment can pass on (its output or a file it opens)."""
    verb, args = segment.words[0], list(segment.words[1:])
    words = [pair.partition("=")[2] for pair in segment.assigns]
    if verb in _SILENT_VERBS:
        return words
    return [*words, verb, *(_copy_sources(args) if verb in {"cp", "mv"} else args)]


def _reads_secret(expanded: Sequence[tuple[_Segment, list[_Segment]]], base: Path | None) -> bool:
    """A secret file named as an operand, redirect or inline-code token, or fed to a run-time file pick.

    A run-time pick (``$(...)``, ``xargs``, ``find -exec``) only counts against secret names in the
    same top-level list element, so ``cd "$(git rev-parse --show-toplevel)" && test -f .env`` passes.
    """
    dynamic: set[int] = set()
    for original, variants in expanded:
        if any(_code_reads_secret(code) for code in original.code):
            return True
        for segment in variants:
            if any(_word_hits(target, base) for target in segment.reads) or _segment_reads_secret(
                segment, base
            ):
                return True
            if segment.words[0] not in _META_VERBS and (
                segment.dynamic or any(_has_substitution(word) for word in segment.words)
            ):
                dynamic.add(segment.group)
    return any(
        _word_hits(word, base)
        for _, variants in expanded
        for segment in variants
        if segment.group in dynamic
        for word in _mentioned_words(segment)
    )


def _pipelines(segments: Sequence[_Segment]) -> Iterator[list[_Segment]]:
    group: list[_Segment] = []
    for segment in segments:
        if group and not segment.piped:
            yield group
            group = []
        group.append(segment)
    if group:
        yield group


def _dumps_environment(verb: str, args: Sequence[str]) -> bool:
    names = [arg for arg in args if not arg.startswith("-")]
    options = {arg for arg in args if arg.startswith("-")}
    plain = bool(names) and set(names) <= _PLAIN_ENV_VARS
    if verb == "printenv":
        return not plain or not options <= {"-0", "--null"}
    if verb in {"declare", "typeset", "readonly"} and any("p" in option for option in options):
        return not plain
    if verb in {"export", "declare", "typeset", "readonly"}:
        return not args or "-p" in args or not names
    if verb == "compgen":
        return any(arg in {"-v", "-e"} or arg in {"variable", "export"} for arg in args)
    return verb == "env" or (verb == "set" and not args)


def _commit_skips_hooks(args: Sequence[str]) -> bool:
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg == "--":
            return False
        if arg.startswith("--") or not arg.startswith("-"):
            continue
        for position, flag in enumerate(arg[1:], start=1):
            if flag == "n":
                return True
            if flag in "mFcCt":
                index += 1 if position == len(arg) - 1 else 0
                break
    return False


def _push_forces(args: Sequence[str]) -> bool:
    lease = any(arg.startswith("--force-with-lease") for arg in args)
    for arg in args:
        if arg == "--force" or arg.startswith("--force="):
            return True
        if arg.startswith("-") and not arg.startswith("--") and "f" in arg[1:]:
            return True
        if arg.startswith("+") and not lease:
            return True
    return False


def _rm_deletes_root(args: Sequence[str]) -> bool:
    recursive = False
    targets: list[str] = []
    options_done = False
    for arg in args:
        if options_done or not arg.startswith("-") or arg == "-":
            targets.append(arg)
        elif arg == "--":
            options_done = True
        elif arg == "--no-preserve-root":
            return True
        elif arg == "--recursive" or (not arg.startswith("--") and set(arg[1:]) & {"r", "R"}):
            recursive = True
    if not recursive:
        return False
    for target in targets:
        normal = target.replace("${HOME}", "$HOME").removesuffix("/*").rstrip("/")
        if normal in {"", "~", "$HOME", "/.", "~/."}:
            return True
    return False


def _compose_prints_config(verb: str, args: Sequence[str]) -> bool:
    if verb == "docker":
        if "compose" not in args:
            return False
        args = args[list(args).index("compose") + 1 :]
    elif verb != "docker-compose":
        return False
    index = 0
    while index < len(args) and args[index].startswith("-"):
        index += 2 if args[index] in _COMPOSE_VALUE_OPTIONS else 1
    if index >= len(args) or args[index] not in {"config", "convert"}:
        return False
    rest = args[index + 1 :]
    lists_names = any(arg in _COMPOSE_NAME_LISTS or arg.startswith("--hash") for arg in rest)
    if lists_names and "--environment" not in rest and "--variables" not in rest:
        return False
    return not any(arg in {"-q", "--quiet"} for arg in rest)


def _kubectl_prints_secret(args: Sequence[str]) -> bool:
    """``kubectl get`` of a Secret (``secret/name``, comma lists, any option order) with its data shown."""
    positional: list[str] = []
    output, templated, index = "", False, 0
    while index < len(args):
        arg = args[index]
        name, has_value, value = arg.partition("=")
        nxt = args[index + 1] if index + 1 < len(args) else ""
        if name in {"-o", "--output"}:
            output = value if has_value else nxt
        elif arg.startswith("-o") and len(arg) > 2:
            output = arg[2:].lstrip("=")
        elif name == "--template":
            templated = True
        elif not arg.startswith("-"):
            positional.append(arg)
        index += 2 if arg.startswith("-") and not has_value and name in _KUBECTL_VALUE_OPTIONS else 1
    if "get" not in positional:
        return False
    resources = positional[positional.index("get") + 1 :]
    secret = any(
        _SECRET_RESOURCE.fullmatch(part.split("/", 1)[0]) for word in resources for part in word.split(",")
    )
    return secret and (templated or output.lower().startswith(_SECRET_FORMATS))


def _segment_deny_reason(segment: _Segment) -> str:
    verb, args = segment.words[0], segment.words[1:]
    hooks_override = any(c.lower().startswith("core.hookspath") for c in segment.git_config) or any(
        "hookspath" in assignment.lower() for assignment in segment.assigns
    )
    checks = (
        (_dumps_environment(verb, args), "dumps the environment"),
        ("--no-verify" in args, "bypasses git hooks"),
        (hooks_override, "bypasses git hooks"),
        (verb == "git" and args[:1] == ("commit",) and _commit_skips_hooks(args[1:]), "bypasses git hooks"),
        (verb == "git" and args[:1] == ("push",) and _push_forces(args[1:]), "force-pushes without a lease"),
        (verb == "rm" and _rm_deletes_root(args), "deletes a root or home tree"),
        (_compose_prints_config(verb, args), "prints interpolated env"),
        (verb == "kubectl" and _kubectl_prints_secret(args), "prints Kubernetes secret data"),
        (any(_ENV_API.search(code) for code in segment.code), "reads the environment"),
        (
            any(_SECRET_VAR.search(text) for text in (*segment.reads, *segment.expands))
            or (verb in {"echo", "printf"} and any(_SECRET_VAR.search(arg) for arg in args)),
            "prints a secret environment variable",
        ),
    )
    return next((why for hit, why in checks if hit), "")


def _defines_git_alias(segment: _Segment) -> bool:
    if any(config.lower().startswith("alias.") for config in segment.git_config):
        return True
    if any(a.upper().startswith("GIT_CONFIG") and "alias." in a.lower() for a in segment.assigns):
        return True
    verb, args = segment.words[0], segment.words[1:]
    if verb != "git" or args[:1] != ("config",):
        return False
    reads_only = {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "-l", "--list", "get", "list"}
    if reads_only & set(args[1:]):
        return False
    return any(arg.lower().startswith("alias.") for arg in args[1:])


def _gh_api_writes(args: Sequence[str]) -> bool:
    """``gh api`` with a write method, or with fields (which make it a POST)."""
    method, fields, index = "", [], 0
    while index < len(args):
        arg = args[index]
        name, has_value, value = arg.partition("=")
        if name in {"-X", "--method"}:
            method = value if has_value else (args[index + 1] if index + 1 < len(args) else "")
        elif arg.startswith("-X") and len(arg) > 2:
            method = arg[2:]
        elif name in {"-f", "-F", "--field", "--raw-field", "--input"}:
            fields.append(value if has_value else (args[index + 1] if index + 1 < len(args) else ""))
        elif arg[:2] in {"-f", "-F"} and len(arg) > 2:
            fields.append(arg[2:])
        index += 1
    if method:
        return method.upper() in {"POST", "PUT", "PATCH", "DELETE"}
    if "graphql" in args and "--input" not in args:
        return any("mutation" in field or "@" in field for field in fields)
    return bool(fields)


def _segment_ask_reason(segment: _Segment) -> str:
    verb, args = segment.words[0], segment.words[1:]
    checks = (
        (_defines_git_alias(segment), "defines a git alias"),
        (verb == "gh" and args[:1] == ("api",) and _gh_api_writes(args[1:]), "writes to GitHub"),
    )
    return next((why for hit, why in checks if hit), "")


def _searches_tree(verb: str, args: Sequence[str], base: Path | None) -> bool:
    """A recursive grep, or an rg/ag that also reads hidden or ignored files, with no file filter."""
    shorts = "".join(arg[1:] for arg in args if arg[:1] == "-" and arg[1:2] != "-")
    if verb in {"grep", "egrep", "fgrep"}:
        return _grep_searches_tree(args, shorts, base)
    if verb not in {"rg", "ag"}:
        return False
    unrestricted = bool(_RG_UNRESTRICTED & set(args)) or "u" in shorts or "." in shorts
    if not (unrestricted or any(arg.startswith("--no-ignore") for arg in args)):
        return False
    globs = [args[i + 1] for i, arg in enumerate(args[:-1]) if arg in {"-g", "--glob", "--iglob"}]
    globs += [arg.split("=", 1)[1] for arg in args if arg.startswith(("--glob=", "--iglob="))]
    includes = [glob for glob in globs if not glob.startswith("!")]
    typed = any(arg in {"-t", "--type"} or arg.startswith("--type=") for arg in args)
    return not (typed or (includes and not any(_pattern_may_match_secret(p) for p in includes)))


def _grep_searches_tree(args: Sequence[str], shorts: str, base: Path | None) -> bool:
    recursive = bool(
        {"-r", "-R", "--recursive", "--dereference-recursive", "--directories=recurse"} & set(args)
    )
    recursive = recursive or bool(set(shorts) & {"r", "R"}) or "recurse" in args
    includes = [arg.split("=", 1)[1] for arg in args if arg.startswith("--include=")]
    includes += [args[i + 1] for i, arg in enumerate(args[:-1]) if arg == "--include"]
    if not recursive or (includes and not any(_pattern_may_match_secret(p) for p in includes)):
        return False
    if base is None:
        return True
    targets = [args[index] for index in _search_args("grep", args)[1]]
    if targets and all((base / target).is_file() for target in targets):
        return False
    follow = bool({"-R", "--dereference-recursive"} & set(args)) or "R" in shorts
    return _tree_may_hold_secret(base, targets or ["."], follow)


def _tree_may_hold_secret(base: Path, targets: Sequence[str], follow: bool) -> bool:
    """Whether a recursive search of ``targets`` could open a secret file.

    Walks at most ``_TREE_WALK_LIMIT`` entries without following symlinks (``grep -r`` skips the ones
    it meets; ``-R`` follows them, so any symlink counts). A target outside ``base`` counts as a hit.
    """
    try:
        root = base.resolve()
        stack: list[str] = []
        for target in targets:
            if _GLOB_CHARS.search(target) or "$" in target or "`" in target or is_secret_path(target):
                return True
            path = (base / os.path.expanduser(target)).resolve()
            if path != root and (root not in path.parents or is_secret_path(os.path.relpath(path, root))):
                return True
            if path.is_dir():
                stack.append(str(path))
        seen = 0
        while stack:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    seen += 1
                    if seen > _TREE_WALK_LIMIT or is_secret_path(os.path.relpath(entry.path, root)):
                        return True
                    if entry.is_symlink():
                        if follow:
                            return True
                    elif entry.is_dir(follow_symlinks=False) and entry.name not in _TREE_SKIP_DIRS:
                        stack.append(entry.path)
    except OSError:
        return True
    return False


def _file_operands(segment: _Segment) -> list[str]:
    """Operands a content verb may open as files (not patterns, programs, URLs or copy destinations)."""
    verb, args = segment.words[0], list(segment.words[1:])
    if verb in {"cp", "mv"}:
        return _copy_sources(args)
    if verb in {"curl", "wget"}:
        uploads = {"-T", "--upload-file", "-K", "--config"}
        return [
            arg
            for index, arg in enumerate(args)
            if arg.startswith(("@", "file:")) or "=@" in arg or (index and args[index - 1] in uploads)
        ]
    tool = _search_tool(verb, args)
    if tool is not None:
        return [args[tool[1] + index] for index in _search_args(tool[0], args[tool[1] :])[1]]
    operands: list[str] = []
    for arg in args:
        if arg.startswith("-") and "=" not in arg:
            continue
        value = arg.split("=", 1)[1] if arg.startswith("--") else arg
        if not _URL.match(value) or value.startswith("file:"):
            operands.append(value)
    return operands


def _picked_at_run_time(word: str) -> bool:
    """A command substitution, or a variable other than a plain setting that the command never assigned."""
    return _has_substitution(word) or any(
        match.group(1) not in _PLAIN_ENV_VARS for match in _DYNAMIC_REF.finditer(word)
    )


def _runtime_read_reason(expanded: Sequence[tuple[_Segment, list[_Segment]]], base: Path | None) -> str:
    for original, variants in expanded:
        verb = original.words[0]
        if verb in _CONTENT_VERBS and (
            original.dynamic
            or any(_picked_at_run_time(word) for segment in variants for word in _file_operands(segment))
        ):
            return "reads files it picks at run time, which could include secrets"
        if _searches_tree(verb, original.words[1:], base):
            return "searches a directory tree that may hold secret files"
    return ""


def _deny_reason(text: str, segments: Sequence[_Segment], bodies: Sequence[str]) -> str:
    if re.search(r"\b(echo|printf)\b", text) and _SECRET_VAR.search(text):
        return "prints a secret environment variable"
    joined = [" ".join(segment.words) for segment in segments]
    why = next((why for pattern, why in _DENY_PATTERNS if any(map(pattern.search, [text, *joined]))), "")
    why = why or next((why for pattern, why in _SEGMENT_DENY_PATTERNS if any(map(pattern.match, joined))), "")
    if why:
        return why
    if any(_DOWNLOAD_EXEC.search(item) or _PROCESS_SUB_DOWNLOAD.search(item) for item in (text, *bodies)):
        return "runs downloaded code"
    for group in _pipelines(segments):
        verbs = [segment.words[0] for segment in group]
        first = next((i for i, verb in enumerate(verbs) if verb in {"curl", "wget"}), None)
        if first is not None and any(_INTERPRETER.fullmatch(verb) for verb in verbs[first + 1 :]):
            return "pipes a download into an interpreter"
    for segment in segments:
        why = _segment_deny_reason(segment)
        if why:
            return why
    return ""


def shell_gate(command: str, cwd: Path | None = None) -> Decision:
    """Decide whether the agent may run ``command`` without a human (``cwd`` resolves globs/links)."""
    text = command.strip()
    if not text:
        return Decision(ALLOW)
    if len(text) > _MAX_COMMAND_CHARS:
        return Decision(ASK, "Human approval required: this command is too long to check.")
    docs: dict[str, tuple[str, bool]] = {}
    try:
        text = _extract_heredocs(text, docs)
        segments = parse_command(text, 0, docs)
        values = _assigned_values(segments)
        expanded = [(segment, _with_variables(segment, values)) for segment in segments]
        reads_secret = _reads_secret(expanded, cwd)
    except _UnparseableError as exc:
        return Decision(ASK, f"Human approval required: {exc.reason}.")
    if reads_secret:
        return Decision(DENY, "This command reads a secret-bearing file. Use the .env.example instead.")
    why = _deny_reason(text, segments, [body for body, _ in docs.values()])
    if why:
        return Decision(DENY, f"Blocked: this command {why}.")
    texts = [text, *(" ".join(segment.words) for segment in segments)]
    why = next((reason for reason in map(_segment_ask_reason, segments) if reason), "")
    why = why or next((why for pattern, why in _ASK_PATTERNS if any(pattern.search(t) for t in texts)), "")
    why = why or _runtime_read_reason(expanded, cwd)
    return Decision(ASK, f"Human approval required: this command {why}.") if why else Decision(ALLOW)


# -------------------------------------------------------------------------------- MCP gate

_DESTRUCTIVE_VERBS = frozenset(
    {
        "delete", "destroy", "drop", "remove", "rm", "purge", "wipe", "erase", "shutdown",
        "reboot", "poweroff", "halt", "stop", "kill", "terminate", "rollback", "revoke",
        "reset", "format", "truncate", "uninstall", "apply", "stopall", "decommission",
    }
)  # fmt: skip
_WRITE_VERBS_MCP = frozenset(
    {
        "create", "update", "set", "put", "post", "send", "write", "run", "exec", "execute",
        "insert", "upsert", "add", "upload", "deploy", "sync", "patch", "edit", "start", "move",
        "restart", "rename", "import", "install", "enable", "disable", "approve", "confirm",
        "merge", "push", "publish", "commit", "trigger", "invoke", "replace", "assign", "grant",
        "attach", "detach", "mount", "unmount", "scale", "resize", "restore", "clone", "copy",
        "migrate", "save", "submit", "modify", "change", "register", "schedule", "wake", "power",
        "transition", "upgrade", "downgrade", "cancel", "rerun", "dismiss", "close", "lock",
        "unlock", "archive", "toggle", "reply", "transfer", "fill", "type", "click", "rotate", "fix",
        "reload", "revert",
    }
)  # fmt: skip
_READ_VERBS_MCP = frozenset(
    {
        "get", "list", "describe", "read", "check", "status", "search", "fetch", "show",
        "smoke", "health", "query", "find", "inspect", "count", "version", "whoami", "view",
        "discover", "summary", "verify", "info", "lookup", "browse", "logs",
    }
)  # fmt: skip


def _short_tool_name(tool_name: str) -> str:
    if tool_name.startswith("mcp__"):
        _server, sep, tool = tool_name[len("mcp__") :].partition("__")
        return tool if sep and tool else tool_name
    return tool_name


def _tool_words(tool_name: str) -> list[str]:
    name = _short_tool_name(tool_name)
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    return [word for word in re.split(r"[^A-Za-z0-9]+", name.lower()) if word]


def _starts_with_read_verb(words: Sequence[str]) -> bool:
    """The name starts with a read verb, after at most one namespace word (``infra_list_nodes``)."""
    if not words:
        return False
    if words[0] in _READ_VERBS_MCP:
        return True
    return len(words) > 1 and words[1] in _READ_VERBS_MCP


def mcp_gate(tool_name: str, tool_input: Mapping[str, Any], allow_globs: Iterable[str] = ()) -> Decision:
    """Allow read-only MCP tools; route anything else to a human.

    A tool is read-only when its leading word, or the word after one namespace word such as
    ``infra_``, is a read verb and no write or destructive verb appears anywhere in its name.
    ``allow_globs`` can allow more tools but never one with a write or destructive verb.
    """
    short = _short_tool_name(tool_name)
    words = _tool_words(tool_name)
    if any(word in _DESTRUCTIVE_VERBS for word in words):
        return Decision(ASK, f"'{short}' looks DESTRUCTIVE; a human must approve this exact call.")
    if tool_input.get("confirm") is True or tool_input.get("plan_only") is False:
        return Decision(ASK, f"'{short}' is being confirmed; a human must approve it.")
    if any(word in _WRITE_VERBS_MCP for word in words):
        return Decision(ASK, f"'{short}' may write; a human must approve it.")
    if any(fnmatch.fnmatchcase(short, pattern) for pattern in allow_globs):
        return Decision(ALLOW)
    if _starts_with_read_verb(words):
        return Decision(ALLOW)
    return Decision(ASK, f"'{short}' may write; a human must approve it.")


# ------------------------------------------------------------------------------- post-edit

_CONTENT_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"), "a private key block"),
    (re.compile(r"-----BEGIN PGP PRIVATE KEY BLOCK-----"), "a private key block"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "a cloud access key id"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"), "a GitHub token"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{60,}"), "a GitHub token"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), "a chat-platform token"),
    (re.compile(r"\bsk-(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{20,}"), "an API secret key"),
    (re.compile(r"\b[rs]k_live_[0-9A-Za-z]{20,}"), "an API secret key"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}(?![0-9A-Za-z_-])"), "a cloud API key"),
    (re.compile(r"\bglpat-[0-9A-Za-z_-]{20,}"), "a GitLab token"),
    (re.compile(r"\bnpm_[A-Za-z0-9]{36}\b"), "a package registry token"),
    (re.compile(r"\beyJ[\w-]{8,}\.eyJ[\w-]{8,}\.[\w-]{8,}\b"), "a JWT"),
    (re.compile(r"\b[\w.-]+\.ts\.net\b"), "a tailnet hostname"),
    (
        re.compile(
            r"(?<![\w.])(?:/Users|/home)/(?!(?:user|username|runner|ubuntu|app|node|nonroot)/)[\w.-]+/"
            r"|\b[A-Za-z]:\\{1,2}Users\\{1,2}\w"
        ),
        "a local machine path",
    ),
)  # fmt: skip
_CRED_KEY = r"[\w.-]*?(?:password|passwd|secret|token|api[_-]?key|apikey|private[_-]?key|access[_-]?key)"
_CREDENTIAL_QUOTED = re.compile(
    rf"(?i)(?<![\w.-]){_CRED_KEY}['\"]?\s*[:=]\s*['\"](?P<value>[^'\"\s]{{8,}})['\"]"
)
_CREDENTIAL_UNQUOTED = re.compile(
    rf"(?i)^\s*(?:-\s+)?['\"]?{_CRED_KEY}['\"]?\s*:\s+(?P<value>[^\s'\"#]{{8,}})\s*(?:#.*)?$"
)
_CREDENTIAL_ASSIGNED = re.compile(
    rf"(?i)(?:^|[\s;&,?])(?:export\s+)?{_CRED_KEY}=(?P<value>[^\s'\"#;&,()\[\]{{}}<>]{{8,}})"
)
_URL_CREDENTIAL = re.compile(r"://[^\s:/@'\"<>]*:(?P<value>[^\s/@'\"]{6,})@(?P<host>[\w.-]+)")
_BEARER = re.compile(r"(?i)\bbearer\s+(?P<value>(?=[\w.~+/=-]*\d)(?=[\w.~+/=-]*[A-Za-z])[\w.~+/=-]{20,})")
_PLACEHOLDER = re.compile(
    r"(?i)^[<$%{]|\$\{|\{\{|changeme|change[_-]me|example|placeholder|dummy|redacted|your[_-]|xxx|\*\*\*"
)
_PLACEHOLDER_WORDS = frozenset({"password", "passwd", "pass", "pwd", "secret", "token", "x-oauth-basic"})
_ATTRIBUTE_CHAIN = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+")
_HAS_DIGIT_OR_SYMBOL = re.compile(r"[\d!@#$%^&*+/=~]")
_PRIVATE_IP = re.compile(
    r"(?<![\w.])(?:10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])|192\.168|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))"
    r"\.\d{1,3}\.\d{1,3}(?!\w|\.\d)"
)
_VERSION_CONTEXT = re.compile(r"(?i)(?:version\W{0,6}|[=~^<>!]=|[\^~])$")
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


def _has_credential(line: str) -> bool:
    for pattern in (_CREDENTIAL_QUOTED, _CREDENTIAL_UNQUOTED, _CREDENTIAL_ASSIGNED):
        for match in pattern.finditer(line):
            value = match.group("value")
            if _PLACEHOLDER.search(value):
                continue
            if pattern is not _CREDENTIAL_QUOTED and not _HAS_DIGIT_OR_SYMBOL.search(value):
                continue
            if pattern is _CREDENTIAL_ASSIGNED and _ATTRIBUTE_CHAIN.fullmatch(value):
                continue
            return True
    return False


def _has_url_credential(line: str) -> bool:
    for match in _URL_CREDENTIAL.finditer(line):
        value, host = match.group("value"), match.group("host").lower()
        if _PLACEHOLDER.search(value) or value.lower() in _PLACEHOLDER_WORDS or "example" in host:
            continue
        if _HAS_DIGIT_OR_SYMBOL.search(value):
            return True
    return False


def _has_bearer_token(line: str) -> bool:
    return any(not _PLACEHOLDER.search(match.group("value")) for match in _BEARER.finditer(line))


def _has_private_ip(line: str) -> bool:
    return any(not _VERSION_CONTEXT.search(line[: match.start()]) for match in _PRIVATE_IP.finditer(line))


def _is_real_email(line: str, match: re.Match[str]) -> bool:
    local, _, domain = match.group(0).rpartition("@")
    domain = domain.lower()
    if local.lower() == "git" or line[match.end() : match.end() + 1] == ":":
        return False
    return not any(domain == safe or domain.endswith(f".{safe}") for safe in _SAFE_EMAIL_DOMAINS)


def scan_content(text: str) -> list[str]:
    """Return ``line N: <kind>`` findings for secret-looking content (never the values)."""
    findings = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if ALLOW_MARKER in line:
            continue
        for pattern, kind in _CONTENT_RULES:
            if pattern.search(line):
                findings.append(f"line {lineno}: {kind}")
        if _has_credential(line):
            findings.append(f"line {lineno}: a hard-coded credential")
        if _has_url_credential(line):
            findings.append(f"line {lineno}: a password in a URL")
        if _has_bearer_token(line):
            findings.append(f"line {lineno}: a bearer token")
        if _has_private_ip(line):
            findings.append(f"line {lineno}: a private or CGNAT IP address")
        for match in _EMAIL.finditer(line):
            if _is_real_email(line, match):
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
        return {
            item["path"]: item["sha256"]
            for item in value
            if isinstance(item, dict)
            and isinstance(item.get("path"), str)
            and isinstance(item.get("sha256"), str)
        }
    return {}


def _read_lock(root: Path) -> dict[str, Any]:
    lock = json.loads((root / LOCK_FILE).read_text(encoding="utf-8"))
    return lock if isinstance(lock, dict) else {}


def _is_safe_rel(rel: str) -> bool:
    """A plain repo-relative POSIX path: not absolute, no drive, no empty, ``.`` or ``..`` part."""
    if not rel or "\\" in rel or rel.startswith("/") or re.match(r"[A-Za-z]:", rel):
        return False
    return not {"", ".", ".."} & set(rel.split("/"))


def lock_drift(root: Path) -> list[str]:
    """Managed files that are missing or edited since the last ``papita agents sync``."""
    if not (root / LOCK_FILE).is_file():
        return []
    try:
        lock = _read_lock(root)
    except (OSError, ValueError):
        return [LOCK_FILE]
    files = _lock_files(lock.get("files"))
    vendor = lock.get("vendor")
    for pack in vendor.values() if isinstance(vendor, dict) else ():
        files.update(_lock_files(pack.get("files") if isinstance(pack, dict) else None))
    drift = []
    for rel, digest in sorted(files.items()):
        path = root / rel
        if not _is_safe_rel(rel):
            drift.append(f"{rel} (unsafe path in {LOCK_FILE})")
        elif not path.is_file():
            drift.append(f"{rel} (missing)")
        elif hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            drift.append(f"{rel} (modified)")
    return drift


def session_context(root: Path) -> str:
    """Orientation note for a new agent session."""
    lines = []
    try:
        lock = _read_lock(root)
    except (OSError, ValueError):
        lock = {}
    listed = lock.get("components")
    components = ", ".join(str(c) for c in listed) if isinstance(listed, list) else ""
    lines.append(
        f"[papita] This repo uses the Papita framework (components: {components or 'see ' + PROJECT_FILE}). "
        "Before changing code that uses a component, read the `papita-framework` skill and its reference "
        "for that component."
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


def _tool_input(data: Mapping[str, Any]) -> Mapping[str, Any]:
    tool_input = data.get("tool_input")
    if isinstance(tool_input, str):
        try:
            tool_input = json.loads(tool_input)
        except ValueError:
            tool_input = {}
    return tool_input if isinstance(tool_input, Mapping) else {}


def _field(data: Mapping[str, Any], *names: str) -> str:
    for source in (data, _tool_input(data)):
        for name in names:
            value = source.get(name)
            if isinstance(value, str) and value:
                return value
    return ""


def _mcp_allowlist(root: Path) -> list[str]:
    try:
        import tomllib  # noqa: PLC0415 - imported late so old interpreters reach the version guard
    except (
        ImportError
    ):  # Python < 3.11: the allowlist only widens what is allowed, so skipping it fails closed
        return []
    try:
        data = tomllib.loads((root / PROJECT_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    agents = data.get("agents")
    mcp = agents.get("mcp") if isinstance(agents, dict) else None
    allow = mcp.get("allow_tools") if isinstance(mcp, dict) else None
    return [str(item) for item in allow] if isinstance(allow, list) else []


def render(check: str, harness: str, decision: Decision | None = None, context: str = "") -> dict[str, Any]:
    """Shape the hook response for the harness (``{}`` when allowed, so normal prompts still apply)."""
    if decision is not None and decision.permission == ALLOW:
        return {}
    if harness == "claude":
        if decision is not None:
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": decision.permission,
                    "permissionDecisionReason": decision.reason or "papita hooks",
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


def _read_guard_event(data: Mapping[str, Any], root: Path) -> Decision:
    tool_input = _tool_input(data)
    if data.get("tool_name") in {"Grep", "Glob"}:
        path = tool_input.get("path")
        pattern = tool_input.get("glob")
        if isinstance(path, str) and path:
            decision = read_guard(path, root)
            if decision.permission != ALLOW:
                return decision
        if isinstance(pattern, str) and (is_secret_path(pattern) or glob_may_match_secret(pattern, root)):
            return Decision(DENY, "This search could read secret-bearing files; narrow the glob.")
        name_pattern = tool_input.get("pattern") if data.get("tool_name") == "Glob" else None
        if isinstance(name_pattern, str) and (
            is_secret_path(name_pattern) or glob_may_match_secret(name_pattern)
        ):
            return Decision(DENY, "This glob targets secret-bearing files; narrow the pattern.")
        return Decision(ALLOW)
    path = _field(data, "file_path", "path", "target_file", "notebook_path")
    if not path:
        return Decision(DENY, "papita read-guard got no file path; a human must approve.")
    return read_guard(path, root)


def _shell_gate_event(data: Mapping[str, Any], root: Path) -> Decision:
    command = _field(data, "command")
    if not command:
        return Decision(ASK, "papita shell-gate got no command; a human must approve.")
    cwd = data.get("cwd")
    base = Path(cwd) if isinstance(cwd, str) and cwd and Path(cwd).is_dir() else root
    return shell_gate(command, base)


def _mcp_gate_event(data: Mapping[str, Any], root: Path) -> Decision:
    tool = _field(data, "tool_name", "tool")
    if not tool:
        return Decision(ASK, "papita mcp-gate got no tool name; a human must approve.")
    return mcp_gate(tool, _tool_input(data), _mcp_allowlist(root))


_GATES = {"read-guard": _read_guard_event, "shell-gate": _shell_gate_event, "mcp-gate": _mcp_gate_event}


def evaluate(check: str, data: Mapping[str, Any], root: Path) -> tuple[Decision | None, str]:
    """Run one check against the hook input (gates fail closed on a malformed event)."""
    if not isinstance(data, Mapping):
        raise TypeError("hook event must be a JSON object")
    if check in _GATES:
        return _GATES[check](data, root), ""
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


def resolve_root(value: str | None) -> Path:
    """``--root`` when it is a directory, else the repo this script is installed in, else the cwd."""
    if value and Path(value).is_dir():
        return Path(value)
    here = Path(__file__).resolve().parent
    if here.name == "hooks" and here.parent.name == ".cursor":
        return here.parent.parent
    return Path.cwd()


def main(argv: list[str] | None = None) -> int:
    """Read the event from stdin, print the response, return the exit code."""
    parser = argparse.ArgumentParser(prog="papita_hooks")
    parser.add_argument(
        "check", choices=["read-guard", "shell-gate", "mcp-gate", "post-edit", "session-start"]
    )
    parser.add_argument("--harness", choices=["cursor", "claude"], default="cursor")
    parser.add_argument("--root", default=None)
    args = parser.parse_args(argv)
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
        decision, context = evaluate(args.check, data, resolve_root(args.root))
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
