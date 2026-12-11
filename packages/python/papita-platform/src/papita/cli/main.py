"""``papita`` command-line entry point."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from papita import __version__
from papita.cli.hub import DEFAULT_CLIENT_LABEL, DEFAULT_PARAM_PREFIX, hub_snippets
from papita.cli.project import run_project_checks
from papita.cli.release import plan_release, prepare_release, render_notes
from papita.cli.secrets_scan import scan_paths, staged_files
from papita.cli.versions import (
    DEFAULT_EXCLUDES,
    Manifest,
    VersionError,
    common_version,
    comparable,
    discover,
    set_version,
    stage,
)


def _doctor_secrets(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    paths = staged_files(root) if args.staged else None
    findings = scan_paths(root, paths)
    for finding in findings:
        print(finding)
    if findings:
        print(
            f"\n{len(findings)} finding(s). Replace with placeholders (192.0.2.0/24, example.com, <owner>) "
            "or mark a reviewed line with 'papita: allow-secret'.",
            file=sys.stderr,
        )
        return 1
    print("no infrastructure identifiers found")
    return 0


def _doctor_project(args: argparse.Namespace) -> int:
    checks = run_project_checks(Path(args.root).resolve())
    for check in checks:
        print(check)
    errors = [c for c in checks if c.level == "error"]
    if not checks:
        print("project contract OK")
    return 1 if errors else 0


def _hub(args: argparse.Namespace) -> int:
    print(
        hub_snippets(
            args.app,
            owner=args.owner,
            namespace=args.namespace,
            project=args.project,
            client_label_key=args.client_label_key,
            secret_prefix=args.secret_prefix,
        )
    )
    return 0


def _versions_list(root: Path, manifests: Sequence[Manifest], args: argparse.Namespace) -> None:
    for manifest in manifests:
        print(manifest.display(root))


def _versions_check(root: Path, manifests: Sequence[Manifest], args: argparse.Namespace) -> None:
    version = common_version(manifests)
    if args.expect and comparable(args.expect) != comparable(version):
        raise VersionError(f"manifests are at {version}, expected {args.expect}")
    print(version)


def _versions_set(root: Path, manifests: Sequence[Manifest], args: argparse.Namespace) -> None:
    changed = set_version(manifests, args.version)
    if args.stage:
        stage(root, changed)
    for path in changed:
        print(path.relative_to(root).as_posix())


_VERSIONS_COMMANDS = {"list": _versions_list, "check": _versions_check, "set": _versions_set}


def _versions(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    manifests = discover(root, (*DEFAULT_EXCLUDES, *args.exclude))
    try:
        _VERSIONS_COMMANDS[args.versions_command](root, manifests, args)
    except VersionError as exc:
        print(f"papita versions: {exc}", file=sys.stderr)
        return 1
    return 0


def _release(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    try:
        if args.release_command == "plan":
            plan = plan_release(root, prerelease=args.prerelease, channel=args.channel)
        else:
            plan = prepare_release(
                root,
                prerelease=args.prerelease,
                channel=args.channel,
                changelog=args.changelog,
                excludes=(*DEFAULT_EXCLUDES, *args.exclude),
            )
    except VersionError as exc:
        print(f"papita release: {exc}", file=sys.stderr)
        return 1
    if args.notes_file and plan.version:
        Path(args.notes_file).write_text(render_notes(plan), encoding="utf-8")
    print(plan.outputs(), end="")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Argument parser (exposed for tests and docs)."""
    parser = argparse.ArgumentParser(prog="papita", description="Papita platform tooling")
    parser.add_argument("--version", action="version", version=f"papita {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="static checks (never touches infrastructure)")
    doctor_sub = doctor.add_subparsers(dest="doctor_command", required=True)
    secrets = doctor_sub.add_parser(
        "secrets", help="scan for private IPs, tailnet names, emails, account ids"
    )
    secrets.add_argument("--root", default=".")
    secrets.add_argument("--staged", action="store_true", help="only scan files staged in git")
    secrets.set_defaults(func=_doctor_secrets)
    project = doctor_sub.add_parser("project", help="check the platform contract of a consumer repo")
    project.add_argument("--root", default=".")
    project.set_defaults(func=_doctor_project)

    hub = sub.add_parser("hub-snippets", help="print placeholder hub YAML for an app (prints only)")
    hub.add_argument("app")
    hub.add_argument("--owner", default="<owner>")
    hub.add_argument("--namespace")
    hub.add_argument("--project", default="default", help="Argo CD AppProject")
    hub.add_argument("--client-label-key", default=DEFAULT_CLIENT_LABEL)
    hub.add_argument("--secret-prefix", default=DEFAULT_PARAM_PREFIX, help="secret-store path prefix")
    hub.set_defaults(func=_hub)

    versions = sub.add_parser(
        "versions", help="list, check or set the shared version of every package manifest"
    )
    versions.add_argument("--root", default=".")
    versions.add_argument(
        "--exclude", action="append", default=[], metavar="GLOB", help="extra path glob to skip"
    )
    versions_sub = versions.add_subparsers(dest="versions_command", required=True)
    versions_sub.add_parser("list", help="print path, ecosystem and version of each manifest")
    check = versions_sub.add_parser("check", help="fail unless all manifests share one version")
    check.add_argument("--expect", help="also require this version (a leading 'v' is ignored)")
    set_cmd = versions_sub.add_parser("set", help="rewrite every manifest to VERSION")
    set_cmd.add_argument("version", help="SemVer 2.0, for example 1.4.0 or 1.4.0-rc.1")
    set_cmd.add_argument("--stage", action="store_true", help="git add the changed files")
    versions.set_defaults(func=_versions)

    release = sub.add_parser("release", help="compute the next version from Conventional Commits and cut it")
    release_sub = release.add_subparsers(dest="release_command", required=True)
    for name, text in (
        ("plan", "print the next version as key=value lines (changes nothing)"),
        ("prepare", "stamp manifests, update the changelog, commit and tag locally (never pushes)"),
    ):
        cmd = release_sub.add_parser(name, help=text)
        cmd.add_argument("--root", default=".")
        cmd.add_argument("--prerelease", action="store_true", help="cut X.Y.Z-<channel>.N instead of X.Y.Z")
        cmd.add_argument("--channel", default="rc", help="pre-release channel: alpha, beta or rc")
        cmd.add_argument("--notes-file", help="write the release notes (Markdown) to this path")
        if name == "prepare":
            cmd.add_argument("--changelog", default="CHANGELOG.md")
            cmd.add_argument("--exclude", action="append", default=[], metavar="GLOB")
    release.set_defaults(func=_release)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI; returns the process exit code."""
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
