"""``papita gitops``: write image pins into a values file and verify pin-only commits.

``pin`` edits a small YAML subset the tool owns: block mappings indented by two spaces,
plain or double-quoted scalars, full-line comments and blank lines. Anything else is
rejected before a byte is written, so a hand-written file is never corrupted. Comments and
key order survive. ``check-commit`` decides whether a commit is a pin-only change. Stdlib only.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import stat
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

MANAGED_HEADER = "# managed by papita gitops pin\n"
MAX_FILE_BYTES = 1_000_000
MAX_PATH_SEGMENTS = 8
MAX_TAG_LENGTH = 128
NEW_FILE_MODE = 0o644

_SEGMENT = re.compile(r"^[A-Za-z0-9_-]+$")
_SEMVER_ID = r"(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)"
_TAG = re.compile(rf"^(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-{_SEMVER_ID}(?:\.{_SEMVER_ID})*)?$")
_DIGEST = re.compile(r"^sha256:[a-f0-9]{64}$")
_ENTRY = re.compile(r"^(?P<indent> *)(?P<key>[A-Za-z0-9_][A-Za-z0-9_./-]*):(?: (?P<value>.*))?$")
_DOC_MARKER = re.compile(r"^(?:---|\.\.\.)(?:\s|$)")
_DOUBLE_QUOTED = re.compile(r'^"(?:[^"\\\x00-\x1f\x7f]|\\["\\/bfnrt]|\\u[0-9a-fA-F]{4})*"$')
_PLAIN = re.compile(r"^(?:[^\s\[\]{}#&*!|>'\"%@`,?:-]|-(?=\S))[^#]*$")
_VALUE_INDICATORS = {
    "[": "flow collections are not supported",
    "{": "flow collections are not supported",
    "&": "anchors are not supported",
    "*": "aliases are not supported",
    "!": "YAML tags are not supported",
    "|": "block scalars are not supported",
    ">": "block scalars are not supported",
    "'": "single-quoted scalars are not supported; use double quotes",
}
_REV_UNSAFE = re.compile(r"[\s\x00-\x1f\x7f]")


class GitopsError(ValueError):
    """Invalid input, an unsupported file shape or a failed git call (exit code 2)."""


class _GitCommandError(GitopsError):
    pass


@dataclass(frozen=True, slots=True)
class ImagePin:
    """One ``--image PATH=TAG@DIGEST`` argument."""

    path: tuple[str, ...]
    tag: str
    digest: str

    @property
    def dotted(self) -> str:
        """The PATH as written on the command line."""
        return ".".join(self.path)


@dataclass(frozen=True, slots=True)
class CommitCheck:
    """Outcome of :func:`check_commit`; ``reason`` explains a failure or summarizes a pass."""

    ok: bool
    reason: str


@dataclass(slots=True)
class _Node:
    key: str
    line: int
    indent: int
    value: str | None = None
    is_scalar: bool = False
    last_line: int = -1
    children: dict[str, _Node] = field(default_factory=dict)


def validate_tag(tag: str) -> str:
    """Return ``tag`` if it is an immutable SemVer 2.0 image tag, else raise :class:`GitopsError`."""
    if tag == "latest":
        raise GitopsError("tag 'latest' is mutable; pin a SemVer release")
    if tag[:1] in {"v", "V"}:
        raise GitopsError(f"tag {tag!r} must not have a leading 'v'")
    if "+" in tag:
        raise GitopsError(f"tag {tag!r} has build metadata ('+' is not valid in OCI tags)")
    if len(tag) > MAX_TAG_LENGTH or not _TAG.fullmatch(tag):
        raise GitopsError(f"tag {tag!r} is not SemVer 2.0 (X.Y.Z or X.Y.Z-pre.N)")
    return tag


def validate_digest(digest: str) -> str:
    """Return ``digest`` if it is ``sha256:`` followed by 64 lowercase hex characters."""
    if not _DIGEST.fullmatch(digest):
        raise GitopsError(f"digest {digest!r} must be sha256:<64 lowercase hex>")
    return digest


def parse_image_spec(spec: str) -> ImagePin:
    """Parse ``PATH=TAG@DIGEST`` (for example ``components.api.image=1.4.0@sha256:...``)."""
    path, sep, ref = spec.partition("=")
    tag, at, digest = ref.rpartition("@")
    if not sep or not at:
        raise GitopsError(f"--image {spec!r} must look like PATH=TAG@DIGEST")
    segments = tuple(path.split("."))
    if len(segments) > MAX_PATH_SEGMENTS:
        raise GitopsError(f"path {path!r} has more than {MAX_PATH_SEGMENTS} segments")
    if not all(_SEGMENT.fullmatch(segment) for segment in segments):
        raise GitopsError(f"path {path!r} must be dot-separated segments of [A-Za-z0-9_-]")
    return ImagePin(segments, validate_tag(tag), validate_digest(digest))


def _unsupported_line(stripped: str) -> str:
    if stripped == "-" or stripped.startswith("- "):
        return "block sequences (lists) are not supported"
    if stripped.startswith("? "):
        return "complex keys are not supported"
    if stripped[:1] in {'"', "'"}:
        return "quoted keys are not supported"
    if stripped.startswith("<<"):
        return "merge keys are not supported"
    return "expected 'key:' or 'key: value' indented by multiples of two spaces"


def _scalar(raw: str) -> str:
    if raw.startswith('"'):
        if not _DOUBLE_QUOTED.fullmatch(raw):
            raise GitopsError(
                "unsupported double-quoted scalar (inline comments and multi-line strings are not supported)"
            )
        return str(json.loads(raw))
    if raw[0] in _VALUE_INDICATORS:
        raise GitopsError(_VALUE_INDICATORS[raw[0]])
    if " #" in raw:
        raise GitopsError("inline comments are not supported; put the comment on its own line")
    if not _PLAIN.fullmatch(raw) or ": " in raw or raw.endswith(":"):
        raise GitopsError(f"unsupported plain scalar {raw!r}; quote it with double quotes")
    return raw


def _parse(text: str) -> tuple[list[str], _Node]:
    if text.startswith("\ufeff"):
        raise GitopsError("a byte-order mark is not supported")
    if "\t" in text:
        raise GitopsError("tabs are not supported")
    if "\r" in text:
        raise GitopsError("carriage returns are not supported; use LF line endings")
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    root = _Node(key="", line=-1, indent=-2)
    stack = [root]
    for number, line in enumerate(lines):
        stripped = line.strip(" ")
        if not stripped or stripped.startswith("#"):
            continue
        try:
            _parse_entry(line, stripped, number, stack)
        except GitopsError as exc:
            raise GitopsError(f"line {number + 1}: {exc}") from None
    return lines, root


def _parse_entry(line: str, stripped: str, number: int, stack: list[_Node]) -> None:
    if _DOC_MARKER.match(line):
        raise GitopsError("document markers (multiple documents) are not supported")
    if stripped.startswith("%"):
        raise GitopsError("directives are not supported")
    match = _ENTRY.fullmatch(line)
    if match is None:
        raise GitopsError(_unsupported_line(stripped))
    indent = len(match["indent"])
    if indent % 2:
        raise GitopsError("indentation must be a multiple of two spaces")
    while stack[-1].indent >= indent:
        stack.pop()
    parent = stack[-1]
    if indent != parent.indent + 2:
        raise GitopsError("unexpected indentation")
    if parent.is_scalar:
        raise GitopsError(f"{parent.key!r} has a value and cannot contain keys")
    key = match["key"]
    if key in parent.children:
        raise GitopsError(f"duplicate key {key!r}")
    node = _Node(key=key, line=number, indent=indent)
    raw = (match["value"] or "").rstrip(" ")
    if raw:
        node.value = _scalar(raw)
        node.is_scalar = True
    parent.children[key] = node
    stack.append(node)
    for ancestor in stack:
        ancestor.last_line = number


def _pin_lines(indent: int, pin: ImagePin) -> dict[str, str]:
    pad = " " * indent
    return {"tag": f"{pad}tag: {json.dumps(pin.tag)}", "digest": f"{pad}digest: {pin.digest}"}


def _insert_after(lines: list[str], node: _Node, new: list[str]) -> None:
    at = len(lines) if node.last_line < 0 else node.last_line + 1
    lines[at:at] = new


def _apply(lines: list[str], root: _Node, pin: ImagePin, *, create: bool) -> bool:
    node = root
    for depth, segment in enumerate(pin.path):
        child = node.children.get(segment)
        where = ".".join(pin.path[: depth + 1])
        if child is None:
            if not create:
                raise GitopsError(f"{where} not found (pass --create to add it)")
            rest = pin.path[depth:]
            base = node.indent + 2
            block = [f"{' ' * (base + 2 * i)}{name}:" for i, name in enumerate(rest)]
            block.extend(_pin_lines(base + 2 * len(rest), pin).values())
            _insert_after(lines, node, block)
            return True
        if child.is_scalar:
            raise GitopsError(f"{where} is a scalar, not a mapping")
        node = child
    wanted = {"tag": pin.tag, "digest": pin.digest}
    rendered = _pin_lines(node.indent + 2, pin)
    missing = []
    changed = False
    for key, value in wanted.items():
        existing = node.children.get(key)
        if existing is None:
            missing.append(rendered[key])
        elif existing.children:
            raise GitopsError(f"{pin.dotted}.{key} is a mapping, not a scalar")
        elif existing.value != value:
            lines[existing.line] = rendered[key]
            changed = True
    if missing:
        _insert_after(lines, node, missing)
    return changed or bool(missing)


def _read(path: Path, *, create: bool) -> tuple[str, int | None]:
    if path.is_symlink():
        raise GitopsError(f"{path} is a symlink; refusing to replace it")
    if not path.exists():
        if not create:
            raise GitopsError(f"{path} does not exist (pass --create to create it)")
        if not path.parent.is_dir():
            raise GitopsError(f"directory {path.parent} does not exist")
        return MANAGED_HEADER, None
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise GitopsError(f"{path} is not a regular file")
    if info.st_size > MAX_FILE_BYTES:
        raise GitopsError(f"{path} is larger than {MAX_FILE_BYTES} bytes")
    try:
        return path.read_bytes().decode("utf-8"), stat.S_IMODE(info.st_mode)
    except UnicodeDecodeError as exc:
        raise GitopsError(f"{path} is not valid UTF-8") from exc


def _write_atomic(path: Path, text: str, mode: int) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def pin_images(path: Path, pins: Sequence[ImagePin], *, create: bool = False) -> bool:
    """Write ``tag`` and ``digest`` for every pin into ``path``; return whether the file changed.

    Args:
        path: The values file (for example ``deploy/chart/values.prod.image.yaml``).
        pins: Parsed ``--image`` arguments; each path may appear once.
        create: Create a missing file and missing intermediate mappings.

    Returns:
        ``True`` when the file was written, ``False`` when every pin was already in place.

    Raises:
        GitopsError: For duplicate paths, a missing path without ``create`` or an unsupported file.
    """
    if not pins:
        raise GitopsError("at least one --image is required")
    seen = [pin.path for pin in pins]
    if len(set(seen)) != len(seen):
        raise GitopsError("each --image path may be given only once")
    text, mode = _read(path, create=create)
    changed = mode is None
    lines, root = _parse(text)
    for pin in pins:
        if _apply(lines, root, pin, create=create):
            changed = True
            lines, root = _parse("\n".join(lines) + "\n")
    if changed:
        _write_atomic(path, "\n".join(lines) + "\n", NEW_FILE_MODE if mode is None else mode)
    return changed


def _git(root: Path, *args: str) -> bytes:
    try:
        return subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", *args],  # noqa: S607
            cwd=root,
            check=True,
            capture_output=True,
        ).stdout
    except FileNotFoundError as exc:
        raise GitopsError("git is not installed") from exc
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode("utf-8", "replace").strip().splitlines()
        raise _GitCommandError(f"git {args[0]} failed: {detail[0] if detail else exc.returncode}") from exc


def _resolve_commit(root: Path, rev: str) -> str:
    if not rev or rev.startswith("-") or _REV_UNSAFE.search(rev) or len(rev) > 256:
        raise GitopsError(f"invalid revision {rev!r}")
    if not root.is_dir():
        raise GitopsError(f"{root} is not a directory")
    try:
        _git(root, "rev-parse", "--git-dir")
    except _GitCommandError as exc:
        raise GitopsError(f"{root} is not a git repository") from exc
    try:
        out = _git(root, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}^{{commit}}")
    except _GitCommandError as exc:
        raise GitopsError(f"{rev!r} is not a commit") from exc
    return out.decode("ascii").strip()


def check_commit(root: Path, rev: str, prefix: str, allow: Sequence[str]) -> CommitCheck:
    """Decide whether ``rev`` is a pin-only commit.

    A pin-only commit has exactly one parent (or none), a subject starting with ``prefix``,
    and changes at least one path, every one matching an ``allow`` glob (``fnmatch`` on
    repo-relative POSIX paths, where ``*`` also matches ``/``).

    Args:
        root: Any directory inside the repository.
        rev: Commit-ish to check.
        prefix: Required start of the commit subject.
        allow: Globs every changed path must match.

    Returns:
        The verdict with a one-line reason.

    Raises:
        GitopsError: For invalid arguments, a missing repository or an unknown revision.
    """
    if not prefix:
        raise GitopsError("--prefix must not be empty")
    if not allow or not all(allow):
        raise GitopsError("at least one non-empty --allow glob is required")
    sha = _resolve_commit(root, rev)
    parents = _git(root, "rev-list", "--parents", "-n1", sha).decode("ascii").split()[1:]
    if len(parents) > 1:
        return CommitCheck(False, f"{sha[:12]} is a merge commit")
    subject = _git(root, "log", "-1", "--no-show-signature", "--format=%s", sha)
    if not subject.decode("utf-8", "replace").rstrip("\n").startswith(prefix):
        return CommitCheck(False, f"{sha[:12]} subject does not start with {prefix!r}")
    raw = _git(root, "diff-tree", "--no-commit-id", "--name-only", "--no-renames", "--root", "-r", "-z", sha)
    paths = [p.decode("utf-8", "surrogateescape") for p in raw.split(b"\0") if p]
    if not paths:
        return CommitCheck(False, f"{sha[:12]} changes no files")
    for path in paths:
        if not any(fnmatch.fnmatchcase(path, glob) for glob in allow):
            return CommitCheck(False, f"{sha[:12]} changes a path outside --allow: {path!r}")
    return CommitCheck(True, f"{sha[:12]} is a pin-only commit ({len(paths)} path(s))")
