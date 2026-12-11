"""``papita`` command-line entry point."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from papita import __version__
from papita.cli.hub import DEFAULT_CLIENT_LABEL, DEFAULT_PARAM_PREFIX, hub_snippets
from papita.cli.project import run_project_checks
from papita.cli.secrets_scan import scan_paths, staged_files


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
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI; returns the process exit code."""
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
