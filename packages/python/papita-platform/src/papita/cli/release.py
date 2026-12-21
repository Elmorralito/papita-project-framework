"""``papita release``: Conventional Commits → next SemVer, changelog, release commit and tag.

Uses the ``git`` CLI only, so it works with SHA-1 and SHA-256 repositories alike. It never
pushes: the caller (a human or the release workflow) pushes the commit and tag atomically.
Commit text only reaches the changelog and the notes file, never the ``key=value`` output.
"""

from __future__ import annotations

import datetime as dt
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from papita.cli.versions import DEFAULT_EXCLUDES, VersionError, discover, parse_semver, set_version, stage

TAG_PREFIX = "v"
RELEASE_SUBJECT = "chore(release): "
CHANGELOG_FLAG = "<!-- version list -->"
PRERELEASE_CHANNELS = ("alpha", "beta", "rc")
EXAMPLE_REFRESH_SCRIPT = Path("scripts/check-template-drift.sh")
EXAMPLE_DIR = Path("examples/minimal-app")
_HEADER = re.compile(r"^(?P<type>[a-z]+)(?:\((?P<scope>[^()\r\n]+)\))?(?P<bang>!)?: (?P<subject>\S.*)$")
_BREAKING_FOOTER = re.compile(r"^BREAKING[ -]CHANGE: ", re.MULTILINE)
_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-([a-z]+)\.(\d+))?$")
_LEVELS = {"patch": 1, "minor": 2, "major": 3}
_SECTIONS = (
    ("breaking", "Breaking changes"),
    ("feat", "Features"),
    ("fix", "Bug fixes"),
    ("perf", "Performance"),
)
_CHANGELOG_HEADER = f"# Changelog\n\n{CHANGELOG_FLAG}\n"


@dataclass(frozen=True, slots=True)
class Commit:
    """A commit whose header follows Conventional Commits."""

    sha: str
    type: str
    scope: str | None
    subject: str
    breaking: bool

    @property
    def level(self) -> str | None:
        """Bump this commit asks for."""
        if self.breaking:
            return "major"
        return {"feat": "minor", "fix": "patch", "perf": "patch"}.get(self.type)


@dataclass(frozen=True, slots=True)
class ReleasePlan:
    """The next release, or ``version=None`` when no commit asks for one."""

    previous: str | None
    version: str | None
    prerelease: bool
    commits: tuple[Commit, ...]

    @property
    def tag(self) -> str | None:
        """Git tag for the release."""
        return f"{TAG_PREFIX}{self.version}" if self.version else None

    def outputs(self) -> str:
        """``key=value`` lines, safe to append to ``$GITHUB_OUTPUT``."""
        return (
            f"release={'true' if self.version else 'false'}\n"
            f"version={self.version or ''}\n"
            f"tag={self.tag or ''}\n"
            f"previous={self.previous or ''}\n"
            f"prerelease={'true' if self.prerelease else 'false'}\n"
        )


def parse_commit(sha: str, message: str) -> Commit | None:
    """Parse a commit message; ``None`` if the header is not a Conventional Commit."""
    header, _, body = message.strip().partition("\n")
    match = _HEADER.match(header.strip())
    if not match:
        return None
    breaking = bool(match["bang"]) or bool(_BREAKING_FOOTER.search(body))
    return Commit(sha, match["type"], match["scope"], match["subject"].strip(), breaking)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["git", *args],  # noqa: S607
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _key(version: str) -> tuple[int, int, int, int, int]:
    match = _VERSION.fullmatch(version)
    if match is None:
        raise VersionError(f"not a release version: {version!r}")
    major, minor, patch, token, number = match.groups()
    rank = PRERELEASE_CHANNELS.index(token) if token in PRERELEASE_CHANNELS else len(PRERELEASE_CHANNELS)
    return int(major), int(minor), int(patch), rank, int(number or 0)


def release_tags(root: Path) -> list[str]:
    """Versions of the ``vX.Y.Z[-token.N]`` tags reachable from HEAD, oldest first."""
    names = _git(root, "tag", "--list", f"{TAG_PREFIX}*", "--merged", "HEAD").split()
    versions = [name.removeprefix(TAG_PREFIX) for name in names]
    return sorted((v for v in versions if _VERSION.fullmatch(v)), key=_key)


def commits_since(root: Path, tag: str | None) -> list[Commit]:
    """Conventional commits after ``tag`` (all history when ``None``), newest first."""
    revision = f"{tag}..HEAD" if tag else "HEAD"
    raw = _git(root, "log", "--format=%H%x1f%B%x1e", revision)
    commits = []
    for record in raw.split("\x1e"):
        sha, sep, message = record.strip().partition("\x1f")
        if not sep or message.startswith(RELEASE_SUBJECT):
            continue
        commit = parse_commit(sha, message)
        if commit:
            commits.append(commit)
    return commits


def bump(version: str, level: str) -> str:
    """Apply ``level`` to a stable version; breaking changes bump minor while major is 0."""
    major, minor, patch = (int(part) for part in version.split("."))
    if level == "major" and major == 0:
        level = "minor"
    if level == "major":
        return f"{major + 1}.0.0"
    if level == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def plan_release(root: Path, *, prerelease: bool = False, channel: str = "rc") -> ReleasePlan:
    """Work out the next version from the commits since the last stable tag."""
    if channel not in PRERELEASE_CHANNELS:
        raise VersionError(f"pre-release channel must be one of {', '.join(PRERELEASE_CHANNELS)}")
    tags = release_tags(root)
    stable = [v for v in tags if "-" not in v]
    base = stable[-1] if stable else None
    commits = tuple(commits_since(root, f"{TAG_PREFIX}{base}" if base else None))
    levels = [c.level for c in commits if c.level]
    if not levels:
        return ReleasePlan(tags[-1] if tags else None, None, prerelease, commits)
    target = bump(base or "0.0.0", max(levels, key=_LEVELS.__getitem__))
    version = target
    if prerelease:
        numbers = [_key(v)[4] for v in tags if v.startswith(f"{target}-{channel}.")]
        version = f"{target}-{channel}.{max(numbers, default=0) + 1}"
    if _git(root, "tag", "--list", f"{TAG_PREFIX}{version}").strip():
        raise VersionError(f"tag {TAG_PREFIX}{version} already exists")
    return ReleasePlan(tags[-1] if tags else None, parse_semver(version), prerelease, commits)


def render_notes(plan: ReleasePlan) -> str:
    """Markdown release notes grouped by change type."""
    groups: dict[str, list[str]] = {key: [] for key, _ in _SECTIONS}
    for commit in plan.commits:
        key = "breaking" if commit.breaking else commit.type
        if key in groups:
            scope = f"**{commit.scope}:** " if commit.scope else ""
            groups[key].append(f"- {scope}{commit.subject} (`{commit.sha[:7]}`)")
    parts = [f"### {title}\n\n" + "\n".join(groups[key]) for key, title in _SECTIONS if groups[key]]
    return "\n\n".join(parts) + "\n"


def update_changelog(path: Path, plan: ReleasePlan, today: dt.date) -> None:
    """Insert the release section right below the changelog's version-list marker."""
    text = path.read_text(encoding="utf-8") if path.exists() else _CHANGELOG_HEADER
    if CHANGELOG_FLAG not in text:
        raise VersionError(f"{path.name} has no {CHANGELOG_FLAG} marker")
    section = f"## {plan.tag} ({today.isoformat()})\n\n{render_notes(plan)}"
    path.write_text(
        text.replace(CHANGELOG_FLAG, f"{CHANGELOG_FLAG}\n\n{section.rstrip()}", 1), encoding="utf-8"
    )


def _changelog_path(root: Path, changelog: str) -> Path:
    """Resolve ``changelog`` under ``root`` and check it can take a new section."""
    path = root / changelog
    if not path.resolve().is_relative_to(root.resolve()):
        raise VersionError(f"changelog {changelog!r} must be inside the repository root")
    if path.is_dir():
        raise VersionError(f"changelog {changelog!r} is a directory")
    if path.exists() and CHANGELOG_FLAG not in path.read_text(encoding="utf-8"):
        raise VersionError(f"{path.name} has no {CHANGELOG_FLAG} marker")
    return path


def refresh_generated_example(root: Path) -> Path | None:
    """Regenerate ``examples/minimal-app`` from the stamped template, when the drift script exists.

    ``examples/`` is excluded from line-level version stamps, but the example is rendered from
    ``copier.yml``'s ``framework_version``. After a stamp the example would otherwise lag the
    template and fail the template-drift check on the release commit.
    """
    script = root / EXAMPLE_REFRESH_SCRIPT
    if not script.is_file():
        return None
    try:
        subprocess.run(  # noqa: S603 - fixed argv, script path is repo-relative
            ["bash", str(script), "--update"],  # noqa: S607
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise VersionError("template drift refresh needs bash on PATH") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip() or f"exit {exc.returncode}"
        raise VersionError(f"failed to regenerate examples/minimal-app: {detail}") from exc
    example = root / EXAMPLE_DIR
    if not example.is_dir():
        raise VersionError("examples/minimal-app is missing after the template refresh")
    return example


def prepare_release(
    root: Path,
    *,
    prerelease: bool = False,
    channel: str = "rc",
    changelog: str = "CHANGELOG.md",
    excludes: Sequence[str] = DEFAULT_EXCLUDES,
    today: dt.date | None = None,
    notes_file: Path | None = None,
) -> ReleasePlan:
    """Stamp every manifest, update the changelog, then create the release commit and tag.

    The changelog is validated and ``notes_file`` (when given) is written before any
    manifest is touched, so a bad path leaves the working tree untouched and cannot fail
    after the release commit and tag exist.
    """
    if _git(root, "status", "--porcelain", "--untracked-files=no").strip():
        raise VersionError("working tree has uncommitted changes")
    plan = plan_release(root, prerelease=prerelease, channel=channel)
    if not plan.version:
        return plan
    changelog_path = _changelog_path(root, changelog)
    if notes_file is not None:
        notes_file.write_text(render_notes(plan), encoding="utf-8")
    changed = set_version(discover(root, excludes), plan.version, root=root)
    update_changelog(changelog_path, plan, today or dt.datetime.now(dt.UTC).date())
    example = refresh_generated_example(root)
    stage(root, [*changed, changelog_path, *([example] if example is not None else [])])
    _git(root, "commit", "--quiet", "-m", f"{RELEASE_SUBJECT}{plan.tag}")
    _git(root, "tag", "--annotate", str(plan.tag), "-m", str(plan.tag))
    return plan
