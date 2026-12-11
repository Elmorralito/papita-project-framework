from __future__ import annotations

import os
import stat
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from papita.mcp import _fs as fs_mod
from papita.mcp._fs import NO_GROUP_OTHER_WRITE, ensure_private_dir

pytestmark = pytest.mark.skipif(not hasattr(os, "geteuid"), reason="POSIX ownership checks")


def _mode(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


@pytest.fixture
def shared(tmp_path: Path) -> Iterator[Path]:
    directory = tmp_path / "shared"
    directory.mkdir(mode=0o700)
    yield directory
    directory.chmod(0o700)


def _lstat_with_owner(monkeypatch: pytest.MonkeyPatch, target: Path, uid: int) -> None:
    real_lstat: Callable[..., os.stat_result] = os.lstat
    names = {str(target), os.path.realpath(target)}

    def fake(path: str | os.PathLike[str], *args: object, **kwargs: object) -> os.stat_result:
        info = real_lstat(path, *args, **kwargs)
        if os.fspath(path) not in names:
            return info
        fields = list(info[:10])
        fields[4] = uid
        return os.stat_result(fields)

    monkeypatch.setattr(fs_mod.os, "lstat", fake)


class TestAncestors:
    def test_pytest_tmp_path_chain_is_accepted(self, tmp_path: Path) -> None:
        ensure_private_dir(tmp_path / "state")
        ensure_private_dir(Path(os.path.realpath(tmp_path)) / "state")
        assert _mode(tmp_path / "state") == 0o700

    @pytest.mark.parametrize("mode", [0o777, 0o770, 0o722])
    def test_shared_non_sticky_grandparent_is_refused(self, shared: Path, mode: int) -> None:
        (shared / "mid").mkdir(mode=0o700)
        shared.chmod(mode)
        with pytest.raises(PermissionError, match="sticky") as caught:
            ensure_private_dir(shared / "mid" / "state")
        assert os.path.realpath(shared) in str(caught.value)
        with pytest.raises(PermissionError, match="sticky"):
            ensure_private_dir(shared / "mid" / "audit", forbidden_mode=NO_GROUP_OTHER_WRITE)

    def test_sticky_world_writable_ancestor_is_accepted(self, shared: Path) -> None:
        (shared / "mid").mkdir(mode=0o700)
        shared.chmod(0o777 | stat.S_ISVTX)
        ensure_private_dir(shared / "mid" / "state")

    def test_symlinked_ancestor_is_checked_where_it_points(self, tmp_path: Path, shared: Path) -> None:
        link = tmp_path / "link"
        link.symlink_to(shared, target_is_directory=True)
        ensure_private_dir(link / "state")
        shared.chmod(0o777)
        with pytest.raises(PermissionError, match="sticky"):
            ensure_private_dir(link / "other")

    def test_foreign_owned_ancestor_is_refused(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        (tmp_path / "mid").mkdir(mode=0o700)
        _lstat_with_owner(monkeypatch, tmp_path / "mid", os.geteuid() + 1)
        with pytest.raises(PermissionError, match="not owned by root or the current user"):
            ensure_private_dir(tmp_path / "mid" / "state")

    def test_root_owned_ancestor_is_accepted(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        (tmp_path / "mid").mkdir(mode=0o755)
        _lstat_with_owner(monkeypatch, tmp_path / "mid", 0)
        ensure_private_dir(tmp_path / "mid" / "state")

    def test_foreign_owned_leaf_is_refused(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        (tmp_path / "state").mkdir(mode=0o700)
        _lstat_with_owner(monkeypatch, tmp_path / "state", os.geteuid() + 1)
        with pytest.raises(PermissionError, match="not owned by the current user"):
            ensure_private_dir(tmp_path / "state")


class TestCreation:
    @pytest.mark.parametrize("forbidden_mode", [fs_mod.NO_GROUP_OTHER_ACCESS, NO_GROUP_OTHER_WRITE])
    def test_missing_parents_are_private_under_a_permissive_umask(
        self, tmp_path: Path, forbidden_mode: int
    ) -> None:
        previous = os.umask(0o002)
        try:
            ensure_private_dir(tmp_path / "a" / "b" / "c", forbidden_mode=forbidden_mode)
        finally:
            os.umask(previous)
        for directory in (tmp_path / "a", tmp_path / "a" / "b", tmp_path / "a" / "b" / "c"):
            assert _mode(directory) == 0o700

    def test_existing_parents_are_left_untouched(self, tmp_path: Path) -> None:
        existing = tmp_path / "existing"
        existing.mkdir()
        existing.chmod(0o755)
        ensure_private_dir(existing / "logs" / "audit", forbidden_mode=NO_GROUP_OTHER_WRITE)
        assert _mode(existing) == 0o755
        assert _mode(existing / "logs") == 0o700
