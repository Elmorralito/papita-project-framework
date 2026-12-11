from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from papita.cli.hub import hub_snippets
from papita.cli.main import main
from papita.cli.project import run_project_checks
from papita.cli.secrets_scan import ALLOW_MARKER, mask, scan_paths, scan_text


def _ip(*octets: int) -> str:
    return ".".join(map(str, octets))


PRIVATE = _ip(10, 20, 30, 40)
CGNAT = _ip(100, 101, 102, 103)
DOC = _ip(192, 0, 2, 10)
TAILNET = "node-a." + "tail1234" + ".ts" + ".net"
EMAIL = "someone" + "@" + "corp-mail.test.dev"
ACCOUNT = "1234" + "5678" + "9012"


@pytest.mark.parametrize(
    ("line", "rule"),
    [
        (f"host: {PRIVATE}", "private-ip"),
        (f"route {CGNAT}/32", "private-ip"),
        (f"url: https://{TAILNET}:8006", "tailnet-hostname"),
        (f"owner: {EMAIL}", "email"),
        (f"arn:aws:iam::{ACCOUNT}:role/x", "aws-account-arn"),
        (f"account_id = {ACCOUNT}", "aws-account-id"),
        ("pool: us-east-1_" + "AbCdEfGhI", "cognito-pool-id"),
        ("mac 52:54:" + "00:ab:cd:ef", "mac-address"),
        ("cd " + "/".join(["", "Users", "jdoe", "src", "app"]), "local-path"),
        ("open " + "/".join(["", "home", "jdoe", "notes.txt"]), "local-path"),
        ("path " + "\\".join(["C:", "Users", "jdoe", "app"]), "local-path"),
    ],
)
def test_detects(line: str, rule: str) -> None:
    findings = list(scan_text(line, Path("f")))
    assert [f.rule for f in findings] == [rule]
    assert line.rsplit(maxsplit=1)[-1] not in str(findings[0])


@pytest.mark.parametrize(
    "line",
    [
        f"host: {DOC}",
        "loopback 127.0.0.1",
        "user@example.com",
        "12345+bot@users.noreply.github.com",
        "version 1.2.3.4.5",
        f"host: {PRIVATE}  # {ALLOW_MARKER}",
        "workdir: /home/runner/work/app",
        "path: ~/.kube/config",
        "mount /home/<user>/data",
    ],
)
def test_allows(line: str) -> None:
    assert list(scan_text(line, Path("f"))) == []


def test_mask_hides_value() -> None:
    assert mask("abcdefghij") == "abc*****ij"
    assert mask("abc") == "***"


def test_scan_tree_skips_and_allowlist(tmp_path: Path) -> None:
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.js").write_text(PRIVATE)
    (tmp_path / "app.py").write_text(f"a = '{PRIVATE}'\nb = '{CGNAT}'\n")
    (tmp_path / ".papita").mkdir()
    (tmp_path / ".papita" / "doctor-allowlist.txt").write_text(f"# reviewed\n{CGNAT}\n")
    findings = scan_paths(tmp_path)
    assert [(str(f.path), f.line) for f in findings] == [("app.py", 1)]


def test_cli_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "ok.txt").write_text("nothing here")
    assert main(["doctor", "secrets", "--root", str(tmp_path)]) == 0
    (tmp_path / "bad.txt").write_text(f"ip {PRIVATE}")
    assert main(["doctor", "secrets", "--root", str(tmp_path)]) == 1
    assert PRIVATE not in capsys.readouterr().out


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)  # noqa: S603, S607


def test_project_checks(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text(
        "on: [pull_request_target]\njobs:\n  a:\n    steps:\n"
        "      - uses: actions/checkout@v4\n"
        "      - uses: actions/setup-python@" + "a" * 40 + "\n"
        "      - uses: ./.github/actions/local\n"
        "  b:\n    uses: org/repo/.github/workflows/x.yml@main\n    secrets: inherit\n"
    )
    (tmp_path / ".env").write_text("X=1")
    (tmp_path / ".gitignore").write_text("node_modules\n")
    _git(tmp_path, "add", "-f", ".env")
    messages = [c.message for c in run_project_checks(tmp_path)]
    assert "action not pinned to a commit SHA: actions/checkout@v4" in messages
    assert "action not pinned to a commit SHA: org/repo/.github/workflows/x.yml@main" in messages
    assert not any("setup-python" in m for m in messages)
    assert "forbidden workflow pattern: pull_request_target trigger" in messages
    assert "forbidden workflow pattern: secrets: inherit" in messages
    assert "missing top-level permissions block" in messages
    assert "must ignore .env" in messages
    assert "environment file is tracked by git" in messages
    assert "required file missing" in messages


def test_hub_snippets() -> None:
    out = hub_snippets("demo-app")
    assert "https://github.com/<owner>/demo-app.git" in out
    assert "/<org>/<cluster>/demo-app/prod/database-url" in out
    assert "papita.io/client: demo-app" in out
    assert out.count("automated:") == 1
    custom = hub_snippets("demo-app", client_label_key="example.com/client", secret_prefix="/acme/k8s/")
    assert "example.com/client: demo-app" in custom
    assert "/acme/k8s/demo-app/preprod/app-secrets" in custom
    with pytest.raises(ValueError, match="label key"):
        hub_snippets("demo-app", client_label_key="bad key")
    assert list(scan_text(out, Path("hub"))) == []
    with pytest.raises(ValueError, match="DNS label"):
        hub_snippets("Bad App")
