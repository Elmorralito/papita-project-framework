"""``papita`` command-line entry point."""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from papita import __version__
from papita.cli import agents as agents_cmd
from papita.cli.gitops import GitopsError, check_commit, parse_image_spec, pin_images
from papita.cli.hub import (
    DEFAULT_CLIENT_LABEL,
    DEFAULT_ENV_BRANCH_PREFIX,
    DEFAULT_PARAM_PREFIX,
    hub_snippets,
)
from papita.cli.project import run_project_checks
from papita.cli.release import plan_release, prepare_release, render_notes
from papita.cli.secrets_scan import scan_paths
from papita.cli.versions import (
    DEFAULT_EXCLUDES,
    Manifest,
    VersionError,
    common_version,
    comparable,
    discover,
    set_version,
    stage,
    stale_internal_ranges,
)

_TOOL_ERRORS = (ValueError, subprocess.CalledProcessError, OSError)


def _tool_error(command: str, exc: Exception) -> int:
    """Report ``exc`` as one line on stderr instead of a traceback."""
    print(f"papita {command}: {exc}", file=sys.stderr)
    return 1


def _doctor_secrets(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    try:
        findings = scan_paths(root, staged=args.staged, include_ignored=args.include_ignored)
    except _TOOL_ERRORS as exc:
        return _tool_error("doctor", exc)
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
    try:
        checks = run_project_checks(Path(args.root).resolve())
    except _TOOL_ERRORS as exc:
        return _tool_error("doctor", exc)
    for check in checks:
        print(check)
    errors = [c for c in checks if c.level == "error"]
    if not checks:
        print("project contract OK")
    return 1 if errors else 0


def _hub(args: argparse.Namespace) -> int:
    try:
        text = hub_snippets(
            args.app,
            owner=args.owner,
            namespace=args.namespace,
            project=args.project,
            client_label_key=args.client_label_key,
            secret_prefix=args.secret_prefix,
            env_branch_prefix=args.env_branch_prefix,
            target=args.target,
        )
    except ValueError as exc:
        return _tool_error("hub-snippets", exc)
    print(text, end="")
    return 0


def _compose(args: argparse.Namespace) -> int:
    # Imported here so `papita doctor secrets` can run from a source tree
    # before optional dependencies such as pydantic are installed.
    from papita.cli.compose import ComposeError, check_compose, render_bundle  # noqa: PLC0415

    root = Path(args.root).resolve()
    try:
        if args.compose_command == "check":
            findings = check_compose(root, args.env)
        else:
            manifest = render_bundle(root, args.env, Path(args.out), args.revision)
            print(manifest)
            return 0
    except (ComposeError, OSError) as exc:
        return _tool_error("compose", exc)
    for finding in findings:
        print(finding, file=sys.stderr)
    if findings:
        return 1
    print("compose check OK")
    return 0


def _gitops(args: argparse.Namespace) -> int:
    try:
        if args.gitops_command == "pin":
            pins = [parse_image_spec(spec) for spec in args.image]
            changed = pin_images(Path(args.file), pins, create=args.create)
            print(f"changed={'true' if changed else 'false'}")
            return 0
        result = check_commit(Path(args.root), args.rev, args.prefix, args.allow)
    except (GitopsError, OSError) as exc:
        print(f"papita gitops: {exc}", file=sys.stderr)
        return 2
    print(f"papita gitops: {result.reason}", file=sys.stderr)
    return 0 if result.ok else 1


def _versions_list(root: Path, manifests: Sequence[Manifest], args: argparse.Namespace) -> None:
    for manifest in manifests:
        print(manifest.display(root))


def _versions_check(root: Path, manifests: Sequence[Manifest], args: argparse.Namespace) -> None:
    version = common_version(manifests)
    if args.expect and comparable(args.expect) != comparable(version):
        raise VersionError(f"manifests are at {version}, expected {args.expect}")
    stale = stale_internal_ranges(manifests, version, root=root)
    if stale:
        raise VersionError(f"sibling dependency ranges are not at {version}: {'; '.join(stale)}")
    print(version)


def _versions_set(root: Path, manifests: Sequence[Manifest], args: argparse.Namespace) -> None:
    changed = set_version(manifests, args.version, root=root)
    if args.stage:
        stage(root, changed)
    for path in changed:
        print(path.relative_to(root).as_posix())


_VERSIONS_COMMANDS = {"list": _versions_list, "check": _versions_check, "set": _versions_set}


def _versions(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    try:
        manifests = discover(root, (*DEFAULT_EXCLUDES, *args.exclude))
        _VERSIONS_COMMANDS[args.versions_command](root, manifests, args)
    except _TOOL_ERRORS as exc:
        return _tool_error("versions", exc)
    return 0


def _release(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    notes_file = root / args.notes_file if args.notes_file else None
    try:
        if args.release_command == "plan":
            plan = plan_release(root, prerelease=args.prerelease, channel=args.channel)
            if notes_file is not None and plan.version:
                notes_file.write_text(render_notes(plan), encoding="utf-8")
        else:
            plan = prepare_release(
                root,
                prerelease=args.prerelease,
                channel=args.channel,
                changelog=args.changelog,
                excludes=(*DEFAULT_EXCLUDES, *args.exclude),
                notes_file=notes_file,
            )
    except _TOOL_ERRORS as exc:
        return _tool_error("release", exc)
    print(plan.outputs(), end="")
    return 0


def _verify_agents(root: Path, *, quiet: bool) -> int:
    problems = agents_cmd.verify(root)
    for problem in problems:
        print(f"papita agents: {problem}", file=sys.stderr)
    warning = agents_cmd.version_warning(root)
    if warning is not None:
        print(f"papita agents: {warning}", file=sys.stderr)
    if not problems and not quiet:
        print("agent pack OK")
    return 1 if problems else 0


def _agents(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    try:
        if args.agents_command == "list":
            from papita.cli.vendor import describe_vendor  # noqa: PLC0415

            print("\n".join([*agents_cmd.describe(root), *describe_vendor(root)]))
            return 0
        if args.agents_command == "verify":
            return _verify_agents(root, quiet=args.quiet)
        if args.agents_command == "init":
            result = agents_cmd.init(root, adopt=args.adopt)
        else:
            result = agents_cmd.sync(root, dry_run=args.dry_run, adopt=args.adopt)
    except agents_cmd.AgentsError as exc:
        print(f"papita agents: {exc}", file=sys.stderr)
        return 1
    except _TOOL_ERRORS as exc:
        return _tool_error("agents", exc)
    verb = "would write" if getattr(args, "dry_run", False) else "wrote"
    for rel in result.written:
        print(f"{verb} {rel}")
    for rel in result.removed:
        print(f"removed {rel}")
    for note in result.notes:
        print(f"note: {note}", file=sys.stderr)
    if not (result.written or result.removed):
        print("agent pack up to date")
    return 0


def _add_compose(sub: Any) -> None:
    compose = sub.add_parser("compose", help="check and render a Compose-on-Proxmox bundle (no guest access)")
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--root", default=".")
    compose_sub = compose.add_subparsers(dest="compose_command", required=True)
    check = compose_sub.add_parser("check", parents=[shared], help="fail on guest-invariant violations")
    check.add_argument("--env", help="one environment; default is every environment in the contract")
    render = compose_sub.add_parser("render", parents=[shared], help="write the bundle and manifest.json")
    render.add_argument("--env", required=True)
    render.add_argument("--out", required=True, help="directory to write; created if missing")
    render.add_argument("--revision", help="revision recorded in the manifest (default: git HEAD)")
    compose.set_defaults(func=_compose)


def _add_gitops(sub: Any) -> None:
    gitops = sub.add_parser("gitops", help="pin image tags and digests; verify pin-only commits")
    gitops_sub = gitops.add_subparsers(dest="gitops_command", required=True)
    pin = gitops_sub.add_parser(
        "pin", help="write tag and digest under image mappings; prints changed=true|false"
    )
    pin.add_argument("--file", required=True, help="values file, e.g. deploy/chart/values.prod.image.yaml")
    pin.add_argument(
        "--image",
        action="append",
        required=True,
        metavar="PATH=TAG@DIGEST",
        help="dotted mapping path, SemVer tag (no leading v) and sha256 digest; repeatable",
    )
    pin.add_argument("--create", action="store_true", help="create the file and missing mappings if absent")
    check = gitops_sub.add_parser(
        "check-commit", help="exit 0 if REV is a pin-only commit, 1 if not, 2 on errors"
    )
    check.add_argument("--rev", required=True, help="commit to check")
    check.add_argument("--prefix", required=True, help="required start of the commit subject")
    check.add_argument(
        "--allow",
        action="append",
        required=True,
        metavar="GLOB",
        help="fnmatch glob for repo-relative paths the commit may change; repeatable",
    )
    check.add_argument("--root", default=".", help="directory inside the repository")
    gitops.set_defaults(func=_gitops)


def _add_versions(sub: Any) -> None:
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


def _add_release(sub: Any) -> None:
    release = sub.add_parser("release", help="compute the next version from Conventional Commits and cut it")
    release_sub = release.add_subparsers(dest="release_command", required=True)
    for name, text in (
        ("plan", "print the next version as key=value lines (changes nothing)"),
        (
            "prepare",
            "stamp manifests, refresh the example, update the changelog, commit and tag locally (never pushes)",
        ),
    ):
        cmd = release_sub.add_parser(name, help=text)
        cmd.add_argument("--root", default=".")
        cmd.add_argument("--prerelease", action="store_true", help="cut X.Y.Z-<channel>.N instead of X.Y.Z")
        cmd.add_argument("--channel", default="rc", help="pre-release channel: alpha, beta or rc")
        cmd.add_argument(
            "--notes-file", help="write the release notes (Markdown) to this path (relative to --root)"
        )
        if name == "prepare":
            cmd.add_argument("--changelog", default="CHANGELOG.md")
            cmd.add_argument("--exclude", action="append", default=[], metavar="GLOB")
    release.set_defaults(func=_release)


def _add_agents(sub: Any) -> None:
    agents = sub.add_parser("agents", help="install and verify the framework's agent rules, guides and hooks")
    agents_sub = agents.add_subparsers(dest="agents_command", required=True)
    for name, text in (
        ("init", "create .papita/project.toml and .cursor/AGENTS.md if missing, then sync"),
        ("sync", "render rules, guides, skills and hooks; update agents.lock.json"),
        ("verify", "fail if managed files drifted or hooks are missing"),
        ("list", "show detected stack packs and components"),
    ):
        cmd = agents_sub.add_parser(name, help=text)
        cmd.add_argument("--root", default=".")
        if name == "sync":
            cmd.add_argument("--dry-run", action="store_true", help="print what would change")
        if name in {"init", "sync"}:
            cmd.add_argument(
                "--adopt",
                action="store_true",
                help="take over pre-existing files at managed paths (they are overwritten)",
            )
        if name == "verify":
            cmd.add_argument("--quiet", action="store_true", help="print problems only")
    agents.set_defaults(func=_agents)

    install = agents_sub.add_parser(
        "install", help="install a pinned third-party agent pack (e.g. impeccable)"
    )
    install.add_argument("pack")
    install.add_argument("--root", default=".")
    install.add_argument("--version", help="a non-standard upstream version (requires --sha256)")
    install.add_argument("--sha256", help="SHA-256 of that version's archive")
    install.add_argument("--license-sha256", help="SHA-256 of that version's LICENSE if it changed")
    install.add_argument("--archive", help="use a local copy of the release archive (still hash-verified)")
    install.add_argument("--license-file", help="use a local copy of the LICENSE (still hash-verified)")
    install.add_argument("--replace", action="store_true", help="overwrite an untracked or edited copy")
    install.set_defaults(func=_agents_vendor)
    remove = agents_sub.add_parser("remove", help="uninstall a vendor pack installed by papita")
    remove.add_argument("pack")
    remove.add_argument("--root", default=".")
    remove.add_argument("--force", action="store_true", help="also delete locally edited files")
    remove.set_defaults(func=_agents_vendor)


def _agents_vendor(args: argparse.Namespace) -> int:
    from papita.cli import vendor  # noqa: PLC0415 - keeps `papita --help` fast

    root = Path(args.root).resolve()
    try:
        if args.agents_command == "remove":
            result = vendor.remove(root, args.pack, force=args.force)
        else:
            pin = vendor.resolve_pin(
                args.pack, version=args.version, sha256=args.sha256, license_sha256=args.license_sha256
            )
            print(f"installing {pin.title} {pin.version} ({pin.license}) from {pin.tag}")
            result = vendor.install(
                root,
                pin,
                archive=Path(args.archive) if args.archive else None,
                license_file=Path(args.license_file) if args.license_file else None,
                replace_existing=args.replace,
            )
    except (agents_cmd.AgentsError, OSError) as exc:
        print(f"papita agents: {exc}", file=sys.stderr)
        return 1
    print(f"{len(result.written)} file(s) written, {len(result.removed)} removed")
    for note in result.notes:
        print(f"note: {note}", file=sys.stderr)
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
    secrets.add_argument(
        "--include-ignored",
        action="store_true",
        help="scan gitignored files too when not using --staged",
    )
    secrets.set_defaults(func=_doctor_secrets)
    project = doctor_sub.add_parser("project", help="check the platform contract of a consumer repo")
    project.add_argument("--root", default=".")
    project.set_defaults(func=_doctor_project)

    hub = sub.add_parser(
        "hub-snippets", help="print placeholder Argo CD YAML for an app's GitOps hub PR (prints only)"
    )
    hub.add_argument("app", help="lowercase DNS label; also the repository name")
    hub.add_argument("--owner", default="<owner>", help="GitHub owner of the app repository")
    hub.add_argument("--namespace", help="namespace base, suffixed with -<env> (default: APP)")
    hub.add_argument(
        "--project",
        help="use this existing AppProject for both envs instead of emitting per-env AppProjects",
    )
    hub.add_argument("--client-label-key", default=DEFAULT_CLIENT_LABEL)
    hub.add_argument("--secret-prefix", default=DEFAULT_PARAM_PREFIX, help="secret-store path prefix")
    hub.add_argument(
        "--env-branch-prefix",
        default=DEFAULT_ENV_BRANCH_PREFIX,
        help="git ref prefix of the env branches the Applications track",
    )
    hub.add_argument(
        "--target",
        default="helm",
        choices=("helm", "compose-pve"),
        help="helm prints Argo CD snippets; compose-pve prints hub placeholders",
    )
    hub.set_defaults(func=_hub)
    _add_compose(sub)

    _add_gitops(sub)
    _add_versions(sub)
    _add_release(sub)
    _add_agents(sub)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI; returns the process exit code."""
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
