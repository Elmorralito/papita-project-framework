from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from papita.cli import agents as agents_cmd
from papita.cli.main import main
from papita.cli.project import run_project_checks
from papita.cli.secrets_scan import ALLOW_MARKER, mask, scan_paths, scan_text


def _ip(*octets: int) -> str:
    return ".".join(map(str, octets))


PRIVATE = _ip(10, 20, 30, 40)
CGNAT = _ip(100, 101, 102, 103)
DOC = _ip(192, 0, 2, 10)
TAILNET = "node-a." + "tail1234" + ".ts" + ".net"
EMAIL = "someone" + "@" + "mail.corp.internal"
ACCOUNT = "1234" + "5678" + "9012"
ULA = ":".join(["fd12", "3456", "789a", "", "1"])
ULA_NET = ":".join(["fd00", "ab", "", ""])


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
        (f"the gateway is {PRIVATE}.", "private-ip"),
        ("HOME=" + "/".join(["", "home", "alice"]), "local-path"),
        ("export HOME=" + "/".join(["", "Users", "alice"]) + " # shell", "local-path"),
        ("from: " + "noreply" + "@" + "corp.internal", "email"),
        ("addr " + ULA, "private-ip"),
        ("route " + ULA_NET + "/48", "private-ip"),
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
        "HOME=/home/runner",
        "noreply@example.com",
        "doc net 2001:db8::1",
        "imds " + ":".join(["fd00", "ec2", "", "254"]),
        "ratio fd12:x and fcfc",
        "version " + _ip(10, 2, 3, 4) + ".5.",
    ],
)
def test_allows(line: str) -> None:
    assert list(scan_text(line, Path("f"))) == []


def test_scan_is_linear_on_long_hostname_like_lines() -> None:
    line = "a." * 20_000 + "x"
    started = time.perf_counter()
    assert list(scan_text(line, Path("f"))) == []
    assert [f.rule for f in scan_text(f"{line} {TAILNET}", Path("f"))] == ["tailnet-hostname"]
    assert time.perf_counter() - started < 5


def test_walk_prunes_skipped_directories(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "node_modules" / "deep").mkdir(parents=True)
    (tmp_path / "node_modules" / "deep" / "x.js").write_text(PRIVATE)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("clean")
    visited: list[str] = []
    real_walk = os.walk

    def spy(top: Any, *args: Any, **kwargs: Any) -> Iterator[Any]:
        for entry in real_walk(top, *args, **kwargs):
            visited.append(str(entry[0]))
            yield entry

    monkeypatch.setattr(os, "walk", spy)
    assert scan_paths(tmp_path) == []
    assert any(path.endswith("src") for path in visited)
    assert not any("node_modules" in path for path in visited)


def test_walk_skips_the_framework_checkout(tmp_path: Path) -> None:
    (tmp_path / ".papita-framework" / "docs").mkdir(parents=True)
    (tmp_path / ".papita-framework" / "docs" / "x.md").write_text(f"ip {PRIVATE}\n")
    (tmp_path / ".mypy_cache" / "3.14").mkdir(parents=True)
    (tmp_path / ".mypy_cache" / "3.14" / "x.meta.json").write_text(f"ip {PRIVATE}\n")
    (tmp_path / ".worktrees" / "wt1").mkdir(parents=True)
    (tmp_path / ".worktrees" / "wt1" / "x.py").write_text(f"ip {PRIVATE}\n")
    (tmp_path / "app.py").write_text(f"a = '{PRIVATE}'\n")
    assert [str(f.path) for f in scan_paths(tmp_path)] == ["app.py"]


def test_git_scan_respects_gitignore_unless_include_ignored(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text("cache/\n*.tmp.json\n", encoding="utf-8")
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache" / "leak.txt").write_text(f"ip {PRIVATE}\n", encoding="utf-8")
    (tmp_path / "hook.tmp.json").write_text(f"ip {PRIVATE}\n", encoding="utf-8")
    (tmp_path / "tracked_ignored.tmp.json").write_text(f"ip {PRIVATE}\n", encoding="utf-8")
    _git(tmp_path, "add", "-f", "tracked_ignored.tmp.json")
    (tmp_path / "untracked.py").write_text(f"a = '{PRIVATE}'\n", encoding="utf-8")
    assert sorted(str(f.path) for f in scan_paths(tmp_path)) == [
        "tracked_ignored.tmp.json",
        "untracked.py",
    ]
    included = [str(f.path) for f in scan_paths(tmp_path, include_ignored=True)]
    assert sorted(included) == [
        "cache/leak.txt",
        "hook.tmp.json",
        "tracked_ignored.tmp.json",
        "untracked.py",
    ]


def test_staged_scan_reads_the_index(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _git(tmp_path, "init", "-q")
    source = tmp_path / "app.py"
    source.write_text(f"a = '{PRIVATE}'\n")
    _git(tmp_path, "add", "app.py")
    source.write_text("a = 'clean'\n")
    assert main(["doctor", "secrets", "--root", str(tmp_path), "--staged"]) == 1
    _git(tmp_path, "add", "app.py")
    source.write_text(f"a = '{PRIVATE}'\n")
    assert main(["doctor", "secrets", "--root", str(tmp_path), "--staged"]) == 0
    assert PRIVATE not in capsys.readouterr().out


def test_staged_scan_defaults_to_index_files_only(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / "untracked.py").write_text("clean\n")
    (tmp_path / "staged.py").write_text(f"a = '{PRIVATE}'\n")
    _git(tmp_path, "add", "staged.py")
    (tmp_path / "staged.py").write_text("a = 'clean'\n")
    findings = scan_paths(tmp_path, None, staged=True)
    assert [(str(f.path), f.rule) for f in findings] == [("staged.py", "private-ip")]


def test_staged_scan_skips_submodule_gitlinks(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / "app.py").write_text(f"a = '{PRIVATE}'\n")
    _git(tmp_path, "add", "app.py")
    _git(tmp_path, "update-index", "--add", "--cacheinfo", f"160000,{'ab' * 20},sub")
    findings = scan_paths(tmp_path, None, staged=True)
    assert [(str(f.path), f.rule) for f in findings] == [("app.py", "private-ip")]
    assert scan_paths(tmp_path, [tmp_path / "sub", tmp_path / "missing.py"], staged=True) == []
    assert main(["doctor", "secrets", "--root", str(tmp_path), "--staged"]) == 1
    assert "papita doctor" not in capsys.readouterr().err


def test_cli_errors_are_one_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "package.json").write_text("{not json", encoding="utf-8")
    assert main(["versions", "--root", str(tmp_path), "list"]) == 1
    plain = tmp_path / "plain"
    plain.mkdir()
    assert main(["release", "plan", "--root", str(plain)]) == 1
    assert main(["doctor", "secrets", "--root", str(plain), "--staged"]) == 1
    err = capsys.readouterr().err.splitlines()
    assert [line.split(":", 1)[0] for line in err] == ["papita versions", "papita release", "papita doctor"]
    assert "Traceback" not in "\n".join(err)


def test_doctor_project_and_agents_errors_are_one_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_bytes(b"permissions: {}\n\xff\xfe\n")
    assert main(["doctor", "project", "--root", str(tmp_path)]) == 1

    def broken(root: Path) -> list[str]:
        raise OSError("disk unavailable")

    monkeypatch.setattr(agents_cmd, "describe", broken)
    assert main(["agents", "list", "--root", str(tmp_path)]) == 1
    err = capsys.readouterr().err.splitlines()
    assert [line.split(":", 1)[0] for line in err] == ["papita doctor", "papita agents"]
    assert err[1] == "papita agents: disk unavailable"


@pytest.mark.parametrize(
    "expression",
    [
        "github.head_ref",
        "github.event.pull_request.head.ref",
        "github.event.pull_request.head.label",
        "github.event.head_commit.author.email",
        "github.event.head_commit.author.name",
        "github.event.pull_request.title",
        "github.event.workflow_run.head_branch",
        "github.event.workflow_run.head_commit.message",
        "github.event.commits[0].message",
        "github.event.commits.*.message",
        "github.event.commits.*.author.email",
        "github.event.pages[0].page_name",
        "github.event.pull_request.head.repo.default_branch",
        "github.event.workflow_run.pull_requests[0].head.ref",
        "github.event.comment.body",
        "format('{0}', github.event.issue.title)",
        "toJSON(github.event.commits.*.message)",
    ],
)
def test_workflow_injection_detected(tmp_path: Path, expression: str) -> None:
    assert _injection_flagged(tmp_path, expression)


@pytest.mark.parametrize(
    "expression",
    [
        "github.sha",
        "github.event_name",
        "github.event.pull_request.number",
        "github.event.repository.name",
        "github.event.repository.full_name",
        "github.event.repository.default_branch",
        "github.event.pull_request.base.ref",
        "github.event.pull_request.head.sha",
        "github.event.release.tag_name",
        "github.ref",
        "github.ref_name",
    ],
)
def test_workflow_safe_expressions_allowed(tmp_path: Path, expression: str) -> None:
    assert not _injection_flagged(tmp_path, expression)


def _injection_flagged(root: Path, expression: str) -> bool:
    return _workflow_flagged(root, '      - run: echo "${{ ' + expression + ' }}"\n')


def _workflow_flagged(root: Path, steps: str) -> bool:
    wf = root / ".github" / "workflows"
    wf.mkdir(parents=True, exist_ok=True)
    (wf / "ci.yml").write_text(
        "permissions: {}\non: [push]\njobs:\n  a:\n    steps:\n" + steps,
        encoding="utf-8",
    )
    messages = [c.message for c in run_project_checks(root)]
    return "forbidden workflow pattern: untrusted event data in expression" in messages


TITLE = "${{ github.event.pull_request.title }}"
SCRIPT_SHA = "actions/github-script@" + "c" * 40


@pytest.mark.parametrize(
    "steps",
    [
        f'      - name: greet\n        env:\n          TITLE: {TITLE}\n        run: echo "$TITLE"\n',
        f"      - uses: actions/labeler@{'a' * 40}\n        with:\n          title: {TITLE}\n",
        f"      - if: contains({TITLE[4:-3]}, 'wip')\n        run: echo skip\n",
        f"      - uses: {SCRIPT_SHA}\n        env:\n          TITLE: {TITLE}\n"
        "        with:\n          script: |\n            core.info(process.env.TITLE)\n",
        f"      - uses: actions/other@{'b' * 40}\n        with:\n          script: {TITLE}\n",
        f"      - run: |\n          echo ok\n        env:\n          BODY: >-\n            {TITLE}\n",
        f"      - name: notes\n        with:\n          body: |\n            run: {TITLE}\n",
        f"      # - run: echo {TITLE}\n      - run: echo ok\n",
    ],
)
def test_workflow_injection_ignores_env_with_and_if(tmp_path: Path, steps: str) -> None:
    assert not _workflow_flagged(tmp_path, steps)


@pytest.mark.parametrize(
    "steps",
    [
        f"      - run: |\n          set -eu\n\n          echo {TITLE}\n        env:\n          X: y\n",
        f"      - name: notes\n        run: >-\n          echo\n          {TITLE}\n",
        f"      - shell: bash\n        run:\n          echo {TITLE}\n",
        f"      - {{name: x, run: 'echo {TITLE}'}}\n",
        f"      - with:\n          script: |\n            core.info(`{TITLE}`)\n        uses: '{SCRIPT_SHA}'\n",
        f"      - uses: {SCRIPT_SHA}\n        with:\n          script: core.info('{TITLE}')\n",
        "      - run: echo ${{ github.event.workflow_run.display_title }}\n",
        "      - &greet\n        run: echo ${{ github.event.issue.body }}\n",
    ],
)
def test_workflow_injection_flags_run_and_github_script(tmp_path: Path, steps: str) -> None:
    assert _workflow_flagged(tmp_path, steps)


def test_workflow_injection_composite_action(tmp_path: Path) -> None:
    action = tmp_path / ".github" / "actions" / "x" / "action.yml"
    action.parent.mkdir(parents=True)
    action.write_text(
        "runs:\n  using: composite\n  steps:\n  - shell: bash\n    run: echo " + TITLE + "\n",
        encoding="utf-8",
    )
    messages = [c.message for c in run_project_checks(tmp_path)]
    assert "forbidden workflow pattern: untrusted event data in expression" in messages


@pytest.mark.parametrize(
    "steps",
    [
        "      - run: |\n" + "          echo ${{ github.event[github.event." * 12_000 + "\n",
        "      - run: |\n" + "          ${{ " * 50_000 + "\n",
        "      - run: echo ${{ " + "github.event." * 50_000 + "title }}\n",
        "      - - - " * 50_000 + "\n",
        "      - name: x\n        env:\n" + ("          A: " + TITLE + "\n") * 12_000,
        "      - run: echo ${{ github.sha }}\n" * 18_000,
    ],
)
def test_workflow_injection_scan_is_fast(tmp_path: Path, steps: str) -> None:
    assert len(steps) > 500_000
    started = time.perf_counter()
    _workflow_flagged(tmp_path, steps)
    assert time.perf_counter() - started < 2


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
        "  c:\n    uses: org/sha256-repo/.github/workflows/y.yml@" + "b" * 64 + "\n"
        "  d:\n    uses: org/repo/.github/workflows/z.yml@" + "c" * 50 + "\n"
    )
    (tmp_path / ".env").write_text("X=1")
    (tmp_path / ".gitignore").write_text("node_modules\n")
    _git(tmp_path, "add", "-f", ".env")
    messages = [c.message for c in run_project_checks(tmp_path)]
    assert "action not pinned to a commit SHA: actions/checkout@v4" in messages
    assert "action not pinned to a commit SHA: org/repo/.github/workflows/x.yml@main" in messages
    assert not any("setup-python" in m for m in messages)
    assert not any("sha256-repo" in m for m in messages)
    assert f"action not pinned to a commit SHA: org/repo/.github/workflows/z.yml@{'c' * 50}" in messages
    assert "forbidden workflow pattern: pull_request_target trigger" in messages
    assert "forbidden workflow pattern: secrets: inherit" in messages
    assert "missing top-level permissions block" in messages
    assert "must ignore .env" in messages
    assert "environment file is tracked by git" in messages
    assert "required file missing" in messages


def test_staged_scan_supports_subdirectory_root(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    sub = tmp_path / "packages" / "svc"
    sub.mkdir(parents=True)
    (sub / "app.py").write_text(f"ip = '{PRIVATE}'\n")
    _git(tmp_path, "add", "packages/svc/app.py")

    findings = scan_paths(sub, staged=True)
    assert [(f.path.as_posix(), f.line) for f in findings] == [("app.py", 1)]


def test_walk_skips_git_worktree_pointer_file(tmp_path: Path) -> None:
    # Git worktrees store a regular .git file pointing to the main repo path.
    gitdir = "/".join(["", "home", "alice", "repo", ".git", "worktrees", "wt"])
    (tmp_path / ".git").write_text(f"gitdir: {gitdir}\n")
    (tmp_path / "app.py").write_text("ok = True\n")

    assert scan_paths(tmp_path, include_ignored=True) == []
