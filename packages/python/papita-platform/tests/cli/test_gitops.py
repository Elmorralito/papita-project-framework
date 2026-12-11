from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from papita.cli import gitops
from papita.cli.gitops import (
    MANAGED_HEADER,
    GitopsError,
    ImagePin,
    check_commit,
    parse_image_spec,
    pin_images,
)
from papita.cli.main import main

OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64
PIN_GLOB = "deploy/chart/values.*.image.yaml"
PREFIX = "chore(gitops): pin"

PINS = f"""# image pins for prod (written by CI)
components:
  api:
    # repository lives in values.yaml
    image:
      tag: "1.0.0"
      digest: {OLD}

  worker:
    image:
      tag: "1.0.0"
      digest: {OLD}
# trailing comment
"""


def _pin(path: str, tag: str = "1.2.0", digest: str = NEW) -> ImagePin:
    return parse_image_spec(f"{path}={tag}@{digest}")


def _write(tmp_path: Path, text: str, name: str = "values.prod.image.yaml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


# --- pin: edits -----------------------------------------------------------------------------


def test_updates_existing_pins_and_keeps_everything_else(tmp_path: Path) -> None:
    path = _write(tmp_path, PINS)
    assert pin_images(path, [_pin("components.api.image")]) is True
    expected = PINS.replace(f'tag: "1.0.0"\n      digest: {OLD}', f'tag: "1.2.0"\n      digest: {NEW}', 1)
    assert path.read_text(encoding="utf-8") == expected
    assert expected.count(OLD) == 1


def test_inserts_missing_keys_after_existing_children(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "components:\n  api:\n    image:\n      repository: ghcr.io/example/api\n"
        "      # pinned below\n  web:\n    image:\n      digest: " + OLD + "\n",
    )
    pin_images(path, [_pin("components.api.image"), _pin("components.web.image", "2.0.0-rc.1")])
    assert path.read_text(encoding="utf-8") == (
        "components:\n  api:\n    image:\n      repository: ghcr.io/example/api\n"
        f'      tag: "1.2.0"\n      digest: {NEW}\n'
        "      # pinned below\n  web:\n    image:\n"
        f'      digest: {NEW}\n      tag: "2.0.0-rc.1"\n'
    )


def test_fills_null_mapping_and_null_values(tmp_path: Path) -> None:
    path = _write(tmp_path, "image:\nother:\n  tag:\n  digest:\n")
    pin_images(path, [_pin("image"), _pin("other", "3.0.0")])
    assert path.read_text(encoding="utf-8") == (
        f'image:\n  tag: "1.2.0"\n  digest: {NEW}\nother:\n  tag: "3.0.0"\n  digest: {NEW}\n'
    )


def test_create_adds_missing_intermediate_mappings(tmp_path: Path) -> None:
    path = _write(tmp_path, PINS)
    assert pin_images(path, [_pin("components.migrate.image"), _pin("jobs.nightly.image")], create=True)
    text = path.read_text(encoding="utf-8")
    assert text == PINS.replace(
        "# trailing comment\n",
        f'  migrate:\n    image:\n      tag: "1.2.0"\n      digest: {NEW}\n'
        f'jobs:\n  nightly:\n    image:\n      tag: "1.2.0"\n      digest: {NEW}\n'
        "# trailing comment\n",
    )


def test_missing_path_without_create_is_rejected(tmp_path: Path) -> None:
    path = _write(tmp_path, PINS)
    with pytest.raises(GitopsError, match=r"components\.migrate not found .*--create"):
        pin_images(path, [_pin("components.migrate.image")])
    assert path.read_text(encoding="utf-8") == PINS


def test_create_new_file_with_header(tmp_path: Path) -> None:
    path = tmp_path / "values.preprod.image.yaml"
    with pytest.raises(GitopsError, match="does not exist"):
        pin_images(path, [_pin("components.api.image")])
    assert not path.exists()
    assert pin_images(path, [_pin("components.api.image")], create=True) is True
    assert path.read_text(encoding="utf-8") == (
        f'{MANAGED_HEADER}components:\n  api:\n    image:\n      tag: "1.2.0"\n      digest: {NEW}\n'
    )
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    with pytest.raises(GitopsError, match="directory"):
        pin_images(tmp_path / "missing" / "v.yaml", [_pin("a")], create=True)


def test_no_op_leaves_file_untouched(tmp_path: Path) -> None:
    path = _write(tmp_path, "image:\n  tag: 1.2.0\n  digest: " + NEW)
    before = path.stat()
    assert pin_images(path, [_pin("image")]) is False
    after = path.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert path.read_text(encoding="utf-8") == "image:\n  tag: 1.2.0\n  digest: " + NEW


def test_change_adds_trailing_newline_and_keeps_mode(tmp_path: Path) -> None:
    path = _write(tmp_path, 'image:\n  tag: "1.0.0"\n  digest: ' + OLD)
    path.chmod(0o600)
    inode = path.stat().st_ino
    assert pin_images(path, [_pin("image")]) is True
    assert path.read_text(encoding="utf-8") == f'image:\n  tag: "1.2.0"\n  digest: {NEW}\n'
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.stat().st_ino != inode
    assert sorted(p.name for p in tmp_path.iterdir()) == [path.name]


def test_failed_replace_keeps_original_and_cleans_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(tmp_path, PINS)

    def boom(src: str, dst: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        pin_images(path, [_pin("components.api.image")])
    assert path.read_text(encoding="utf-8") == PINS
    assert sorted(p.name for p in tmp_path.iterdir()) == [path.name]


def test_accepts_supported_shapes(tmp_path: Path) -> None:
    text = (
        "# header\n\n   # oddly indented comment\n"
        "podLabels:\n  app.kubernetes.io/name: api\n"
        'note: "has \\"quotes\\" and # hash"\n'
        "neg: -1\nurl: https://example.com/x?y=1\nempty:\n"
        "image:\n  repository: ghcr.io/example/api\n  tag: '1'\n"
    )
    path = _write(tmp_path, text.replace("  tag: '1'\n", ""))
    assert pin_images(path, [_pin("image")]) is True


def test_rejects_scalar_targets_and_nested_tag(tmp_path: Path) -> None:
    path = _write(tmp_path, "components: none\nimg:\n  tag:\n    x: 1\n")
    with pytest.raises(GitopsError, match="components is a scalar"):
        pin_images(path, [_pin("components.api.image")], create=True)
    with pytest.raises(GitopsError, match=r"img\.tag is a mapping"):
        pin_images(path, [_pin("img")])


def test_rejects_duplicate_paths_and_symlinks(tmp_path: Path) -> None:
    path = _write(tmp_path, PINS)
    with pytest.raises(GitopsError, match="only once"):
        pin_images(path, [_pin("components.api.image"), _pin("components.api.image", "2.0.0")])
    with pytest.raises(GitopsError, match="at least one"):
        pin_images(path, [])
    link = tmp_path / "link.yaml"
    link.symlink_to(path)
    with pytest.raises(GitopsError, match="symlink"):
        pin_images(link, [_pin("components.api.image")])
    with pytest.raises(GitopsError, match="regular file"):
        pin_images(tmp_path, [_pin("a")])


def test_rejects_oversized_and_non_utf8_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "bin.yaml"
    path.write_bytes(b"a: \xff\n")
    with pytest.raises(GitopsError, match="UTF-8"):
        pin_images(path, [_pin("a")])
    monkeypatch.setattr(gitops, "MAX_FILE_BYTES", 3)
    with pytest.raises(GitopsError, match="larger than"):
        pin_images(path, [_pin("a")])


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("a: {b: 1}\n", "flow collections"),
        ("a: [1, 2]\n", "flow collections"),
        ("a: &x 1\n", "anchors"),
        ("a: *x\n", "aliases"),
        ("a: !!str 1\n", "YAML tags"),
        ("---\na: 1\n", "document markers"),
        ("a: 1\n---\nb: 2\n", "document markers"),
        ("a: 1\n...\n", "document markers"),
        ("a:\n\tb: 1\n", "tabs"),
        ("a: |\n  text\n", "block scalars"),
        ("a: >-\n  text\n", "block scalars"),
        ("a:\n  - 1\n", "lists"),
        ("- a\n", "lists"),
        ("a: 'x'\n", "single-quoted"),
        ("a: 1 # note\n", "inline comments"),
        ('a: "1" # note\n', "double-quoted"),
        ('a: "unterminated\n', "double-quoted"),
        ('a: "bad \\x escape"\n', "double-quoted"),
        ("a:\n   b: 1\n", "multiple of two"),
        ("a:\n    b: 1\n", "unexpected indentation"),
        ("  a: 1\n", "unexpected indentation"),
        ("a: 1\na: 2\n", "duplicate key"),
        ("a: 1\n  b: 2\n", "cannot contain keys"),
        ("a: 1\r\n", "carriage returns"),
        ("\ufeffa: 1\n", "byte-order mark"),
        ("? a\n", "complex keys"),
        ('"a": 1\n', "quoted keys"),
        ("<<: x\n", "merge keys"),
        ("%YAML 1.2\na: 1\n", "directives"),
        ("a:b\n", "expected 'key:'"),
        ("a: b: c\n", "plain scalar"),
        ("a: @x\n", "plain scalar"),
        ("a: x#y\n", "plain scalar"),
        ("a: - x\n", "plain scalar"),
        ("a: b:\n", "plain scalar"),
    ],
)
def test_rejects_unsupported_yaml(tmp_path: Path, text: str, message: str) -> None:
    path = _write(tmp_path, text)
    with pytest.raises(GitopsError, match=message):
        pin_images(path, [_pin("a.image")], create=True)
    assert path.read_bytes() == text.encode("utf-8")


def test_unsupported_yaml_errors_name_the_line(tmp_path: Path) -> None:
    path = _write(tmp_path, "# ok\na:\n  b: 1\n  c: [x]\n")
    with pytest.raises(GitopsError, match=r"^line 4: flow collections are not supported$"):
        pin_images(path, [_pin("a")])


# --- pin: argument validation ---------------------------------------------------------------


@pytest.mark.parametrize("tag", ["1.2.3", "0.0.0", "1.2.3-rc.1", "10.20.30-alpha.beta-1.0", "1.0.0-0a"])
def test_accepts_semver_tags(tag: str) -> None:
    assert parse_image_spec(f"a.b={tag}@{NEW}") == ImagePin(("a", "b"), tag, NEW)


@pytest.mark.parametrize(
    ("tag", "message"),
    [
        ("latest", "mutable"),
        ("v1.2.3", "leading 'v'"),
        ("V1.2.3", "leading 'v'"),
        ("1.2", "not SemVer"),
        ("1.2.3+build.1", "build metadata"),
        ("1.2.3-rc.1+sha", "build metadata"),
        ("01.2.3", "not SemVer"),
        ("1.2.3-", "not SemVer"),
        ("1.2.3-rc.01", "not SemVer"),
        ("1.2.3-rc..1", "not SemVer"),
        ("1.2.3 ", "not SemVer"),
        ("", "not SemVer"),
        ("1.2.3-" + "a" * 130, "not SemVer"),
    ],
)
def test_rejects_bad_tags(tag: str, message: str) -> None:
    with pytest.raises(GitopsError, match=message):
        parse_image_spec(f"a={tag}@{NEW}")


@pytest.mark.parametrize(
    "digest",
    ["sha256:" + "A" * 64, "sha256:" + "a" * 63, "sha256:" + "a" * 65, "sha512:" + "a" * 64, "a" * 64, ""],
)
def test_rejects_bad_digests(digest: str) -> None:
    with pytest.raises(GitopsError, match="digest"):
        parse_image_spec(f"a=1.2.3@{digest}")


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        (f"=1.2.3@{NEW}", "segments"),
        (f"a..b=1.2.3@{NEW}", "segments"),
        (f"a.b c=1.2.3@{NEW}", "segments"),
        (f"a/b=1.2.3@{NEW}", "segments"),
        (f"a.$b=1.2.3@{NEW}", "segments"),
        (f"{'.'.join('abcdefghi')}=1.2.3@{NEW}", "more than 8"),
        ("a=1.2.3", "PATH=TAG@DIGEST"),
        (f"a:1.2.3@{NEW}", "PATH=TAG@DIGEST"),
    ],
)
def test_rejects_bad_specs(spec: str, message: str) -> None:
    with pytest.raises(GitopsError, match=message):
        parse_image_spec(spec)


def test_eight_segments_are_allowed() -> None:
    assert len(parse_image_spec(f"{'.'.join('abcdefgh')}=1.2.3@{NEW}").path) == 8


# --- pin: CLI ---------------------------------------------------------------------------------


def test_cli_pin_stdout_is_exactly_changed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = _write(tmp_path, PINS)
    argv = ["gitops", "pin", "--file", str(path), "--image", f"components.api.image=1.2.0@{NEW}"]
    assert main(argv) == 0
    assert capsys.readouterr() == ("changed=true\n", "")
    assert main([*argv, "--image", f"components.worker.image=1.0.0@{OLD}"]) == 0
    assert capsys.readouterr() == ("changed=false\n", "")


def test_cli_pin_errors_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = _write(tmp_path, "a: [x]\n")
    for image in (f"a=latest@{NEW}", f"a=1.0.0@{NEW}"):
        assert main(["gitops", "pin", "--file", str(path), "--image", image]) == 2
        out, err = capsys.readouterr()
        assert out == ""
        assert err.startswith("papita gitops: ")
        assert len(err.splitlines()) == 1
    assert main(["gitops", "pin", "--file", str(tmp_path / "nope.yaml"), "--image", f"a=1.0.0@{NEW}"]) == 2
    assert (
        main(["gitops", "pin", "--file", str(tmp_path / "new.yaml"), "--image", f"a=1.0.0@{NEW}", "--create"])
        == 0
    )
    assert capsys.readouterr().out.endswith("changed=true\n")
    with pytest.raises(SystemExit) as exc:
        main(["gitops", "pin", "--file", str(path)])
    assert exc.value.code == 2


# --- check-commit ---------------------------------------------------------------------------


def _git(root: Path, *args: str) -> str:
    out = subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True)  # noqa: S603, S607
    return out.stdout.strip()


def _init(root: Path) -> Path:
    root.mkdir(exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.name", "Test")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "commit.gpgsign", "false")
    return root


def _commit(root: Path, subject: str, files: dict[str, str | None] | None = None) -> str:
    for rel, text in (files or {}).items():
        path = root / rel
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "--allow-empty", "-m", subject)
    return _git(root, "rev-parse", "HEAD")


@pytest.fixture(autouse=True)
def _isolated_git(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = _init(tmp_path / "repo")
    _commit(root, "feat: init", {"README.md": "demo\n", "deploy/chart/values.yaml": "a: 1\n"})
    return root


def _check(root: Path, rev: str = "HEAD", *allow: str) -> gitops.CommitCheck:
    return check_commit(root, rev, PREFIX, allow or (PIN_GLOB,))


def test_pin_only_commit_passes(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    sha = _commit(repo, f"{PREFIX} api 1.2.0", {"deploy/chart/values.prod.image.yaml": "x: 1\n"})
    result = _check(repo)
    assert result.ok
    assert result.reason == f"{sha[:12]} is a pin-only commit (1 path(s))"
    argv = [
        "gitops",
        "check-commit",
        "--rev",
        sha,
        "--prefix",
        PREFIX,
        "--allow",
        PIN_GLOB,
        "--root",
        str(repo),
    ]
    assert main(argv) == 0
    assert capsys.readouterr().out == ""


def test_extra_path_fails(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _commit(repo, f"{PREFIX} api", {"deploy/chart/values.prod.image.yaml": "x: 1\n", "README.md": "edited\n"})
    result = _check(repo)
    assert not result.ok
    assert result.reason.endswith("changes a path outside --allow: 'README.md'")
    assert _check(repo, "HEAD", PIN_GLOB, "README.md").ok
    argv = [
        "gitops",
        "check-commit",
        "--rev",
        "HEAD",
        "--prefix",
        PREFIX,
        "--allow",
        PIN_GLOB,
        "--root",
        str(repo),
    ]
    assert main(argv) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err.startswith("papita gitops: ")
    assert "README.md" in err


def test_wrong_prefix_fails(repo: Path) -> None:
    _commit(repo, "feat: pin api", {"deploy/chart/values.prod.image.yaml": "x: 1\n"})
    result = _check(repo)
    assert not result.ok
    assert "subject does not start with 'chore(gitops): pin'" in result.reason


def test_merge_commit_fails(repo: Path) -> None:
    _git(repo, "checkout", "-q", "-b", "pin")
    _commit(repo, f"{PREFIX} api", {"deploy/chart/values.prod.image.yaml": "x: 1\n"})
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "feat: other", {"README.md": "other\n"})
    _git(repo, "merge", "-q", "--no-ff", "-m", f"{PREFIX} merged", "pin")
    result = _check(repo)
    assert not result.ok
    assert result.reason.endswith("is a merge commit")


def test_empty_commit_fails(repo: Path) -> None:
    _commit(repo, f"{PREFIX} nothing")
    result = _check(repo)
    assert not result.ok
    assert result.reason.endswith("changes no files")


def test_deletions_and_renames_list_every_path(repo: Path) -> None:
    _commit(repo, f"{PREFIX} add", {"deploy/chart/values.prod.image.yaml": "x: 1\n"})
    _commit(repo, f"{PREFIX} drop", {"deploy/chart/values.prod.image.yaml": None})
    assert _check(repo).ok
    _git(repo, "mv", "README.md", "deploy/chart/values.preprod.image.yaml")
    _commit(repo, f"{PREFIX} rename")
    result = _check(repo)
    assert not result.ok
    assert "'README.md'" in result.reason


def test_earlier_revisions_resolve(repo: Path) -> None:
    _commit(repo, f"{PREFIX} api", {"deploy/chart/values.prod.image.yaml": "x: 1\n"})
    _commit(repo, "feat: later", {"README.md": "later\n"})
    assert _check(repo, "HEAD~1").ok
    assert not _check(repo, "HEAD").ok


def test_root_commit(tmp_path: Path) -> None:
    root = _init(tmp_path / "fresh")
    _commit(root, f"{PREFIX} first", {"deploy/chart/values.prod.image.yaml": "x: 1\n"})
    assert _check(root).ok
    other = _init(tmp_path / "other")
    _commit(other, f"{PREFIX} first", {"deploy/chart/values.prod.image.yaml": "x: 1\n", "app.py": ""})
    assert "'app.py'" in _check(other).reason


def test_unusual_path_names_stay_on_one_line(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _commit(repo, f"{PREFIX} evil", {"deploy/chart/values.prod.image.yaml": "x: 1\n", "a\n::warning::x": ""})
    argv = [
        "gitops",
        "check-commit",
        "--rev",
        "HEAD",
        "--prefix",
        PREFIX,
        "--allow",
        PIN_GLOB,
        "--root",
        str(repo),
    ]
    assert main(argv) == 1
    err = capsys.readouterr().err
    assert len(err.splitlines()) == 1
    assert "'a\\n::warning::x'" in err


@pytest.mark.parametrize("rev", ["nope", "HEAD~5", "-x", "--all", "HEAD\nmain", "", "a" * 300])
def test_bad_revisions_exit_2(repo: Path, rev: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(GitopsError):
        _check(repo, rev)
    argv = [
        "gitops",
        "check-commit",
        f"--rev={rev}",
        "--prefix",
        PREFIX,
        "--allow",
        PIN_GLOB,
        "--root",
        str(repo),
    ]
    assert main(argv) == 2
    err = capsys.readouterr().err
    assert err.startswith("papita gitops: ")
    assert len(err.splitlines()) == 1


def test_not_a_repository_and_bad_arguments_exit_2(tmp_path: Path, repo: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(GitopsError, match="not a git repository"):
        _check(plain)
    with pytest.raises(GitopsError, match="not a directory"):
        _check(tmp_path / "missing")
    with pytest.raises(GitopsError, match="--prefix"):
        check_commit(repo, "HEAD", "", [PIN_GLOB])
    with pytest.raises(GitopsError, match="--allow"):
        check_commit(repo, "HEAD", PREFIX, [""])
    argv = ["gitops", "check-commit", "--rev", "HEAD", "--prefix", PREFIX, "--allow", PIN_GLOB]
    assert main([*argv, "--root", str(plain)]) == 2
    with pytest.raises(SystemExit) as exc:
        main(["gitops", "check-commit", "--rev", "HEAD", "--prefix", PREFIX])
    assert exc.value.code == 2


def test_missing_git_binary_exit_2(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")
    with pytest.raises(GitopsError, match="git is not installed"):
        _check(repo)
