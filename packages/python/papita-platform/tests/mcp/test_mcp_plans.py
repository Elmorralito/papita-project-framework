from __future__ import annotations

import dataclasses
import json
import os
import stat
from datetime import timedelta
from pathlib import Path

import pytest

from papita.mcp import (
    InvalidArgumentsError,
    Plan,
    PlanExpiredError,
    PlanNotFoundError,
    PlanStore,
    PlanTamperedError,
)
from papita.mcp import _fs as fs_mod
from papita.mcp._canonical import canonical_json, sha256_hex


class Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _store(tmp_path: Path | None = None, clock: Clock | None = None) -> PlanStore:
    return PlanStore(tmp_path, clock=clock or Clock())


class TestDigest:
    def test_digest_is_sha256_of_canonical_body(self) -> None:
        plan = _store().create("delete_volume", {"b": 2, "a": [1, "x"]}, diff=["- volume vol-1"])
        assert plan.digest == sha256_hex(canonical_json(plan.body()))
        assert canonical_json(plan.body()).startswith('{"args":{"a":[1,"x"],"b":2}')
        assert plan.compute_digest() == plan.digest
        plan.verify()

    def test_round_trip_and_immutability(self) -> None:
        plan = _store().create(
            "delete_volume", {"target": {"id": 1}}, diff="line one\nline two", precondition="rev-7"
        )
        assert plan.diff == ("line one", "line two")
        again = Plan.from_dict(json.loads(json.dumps(plan.to_dict())))
        assert again == plan
        with pytest.raises(TypeError):
            plan.args["target"] = "other"  # type: ignore[index]
        with pytest.raises(dataclasses.FrozenInstanceError):
            plan.tool = "other"  # type: ignore[misc]

    def test_changed_field_fails_verification(self) -> None:
        plan = _store().create("delete_volume", {"target": "a"}, diff=["x"])
        for change in (
            {"args": {"target": "b"}},
            {"diff": ("y",)},
            {"precondition": "rev-2"},
            {"expires_at": plan.expires_at + 1},
            {"digest": "z" * 64},
        ):
            with pytest.raises(PlanTamperedError):
                dataclasses.replace(plan, **change).verify()  # type: ignore[arg-type]

    @pytest.mark.parametrize(
        "mutate",
        [
            lambda d: d.update(extra=1),
            lambda d: d.update(diff="not a list"),
            lambda d: d.update(diff=[1]),
            lambda d: d.update(args=["x"]),
            lambda d: d.update(created_at=True),
            lambda d: d.update(expires_at="soon"),
        ],
    )
    def test_from_dict_rejects_malformed(self, mutate: object) -> None:
        data = _store().create("delete_volume", {}, diff=["x"]).to_dict()
        mutate(data)  # type: ignore[operator]
        with pytest.raises(PlanTamperedError):
            Plan.from_dict(data)


class TestStore:
    def test_memory_get(self) -> None:
        store = _store()
        plan = store.create("delete_volume", {"target": "a"}, diff=["x"])
        assert store.get(plan.id) == plan

    def test_create_validation(self) -> None:
        store = _store()
        with pytest.raises(InvalidArgumentsError):
            store.create("Bad Name", {}, diff=[])
        with pytest.raises(InvalidArgumentsError):
            store.create("ok_tool", {}, diff=[], ttl=timedelta(days=2))
        with pytest.raises(InvalidArgumentsError):
            store.create("ok_tool", {"x": object()}, diff=[])
        with pytest.raises(InvalidArgumentsError):
            store.create("ok_tool", {"x": float("inf")}, diff=[])
        with pytest.raises(ValueError):
            PlanStore(default_ttl=timedelta(hours=2), max_ttl=timedelta(hours=1))

    def test_expiry(self) -> None:
        clock = Clock()
        store = _store(clock=clock)
        plan = store.create("delete_volume", {}, diff=["x"], ttl=timedelta(minutes=5))
        assert plan.expires_at == plan.created_at + 300
        clock.now += 299
        assert store.get(plan.id) == plan
        clock.now += 1
        assert plan.is_expired(clock.now)
        with pytest.raises(PlanExpiredError):
            store.get(plan.id)
        assert store.get(plan.id, allow_expired=True) == plan

    @pytest.mark.parametrize("plan_id", ["", "../etc/passwd", "A" * 32, 123, "0" * 31])
    def test_malformed_ids_are_not_found(self, plan_id: object, tmp_path: Path) -> None:
        with pytest.raises(PlanNotFoundError):
            _store(tmp_path).get(plan_id)  # type: ignore[arg-type]

    def test_unknown_id(self, tmp_path: Path) -> None:
        with pytest.raises(PlanNotFoundError):
            _store().get("0" * 32)
        with pytest.raises(PlanNotFoundError):
            _store(tmp_path).get("0" * 32)

    def test_file_permissions(self, tmp_path: Path) -> None:
        directory = tmp_path / "plans"
        store = _store(directory)
        plan = store.create("delete_volume", {}, diff=["x"])
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
        assert stat.S_IMODE((directory / f"{plan.id}.json").stat().st_mode) == 0o600
        assert store.get(plan.id) == plan

    @pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX ownership checks")
    @pytest.mark.parametrize("mode", [0o755, 0o740, 0o701])
    def test_shared_directory_is_refused(self, tmp_path: Path, mode: int) -> None:
        directory = tmp_path / "plans"
        directory.mkdir()
        directory.chmod(mode)
        with pytest.raises(PermissionError, match="group/other"):
            _store(directory)

    @pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX ownership checks")
    def test_foreign_owner_is_refused(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(fs_mod.os, "geteuid", lambda: os.stat(tmp_path).st_uid + 1)
        with pytest.raises(PermissionError, match="not owned"):
            _store(tmp_path / "plans")

    def test_tampered_file_is_detected(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        plan = store.create("delete_volume", {"target": "a"}, diff=["x"])
        path = tmp_path / f"{plan.id}.json"
        data = json.loads(path.read_text())
        data["args"]["target"] = "b"
        path.write_text(json.dumps(data))
        with pytest.raises(PlanTamperedError):
            store.get(plan.id)

    @pytest.mark.parametrize("content", ["{not json", "[1, 2]"])
    def test_garbage_file_is_tampered(self, tmp_path: Path, content: str) -> None:
        store = _store(tmp_path)
        plan = store.create("delete_volume", {}, diff=["x"])
        (tmp_path / f"{plan.id}.json").write_text(content)
        with pytest.raises(PlanTamperedError):
            store.get(plan.id)

    def test_plan_copied_under_another_id_is_tampered(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        plan = store.create("delete_volume", {}, diff=["x"])
        other = "f" * 32
        (tmp_path / f"{other}.json").write_text((tmp_path / f"{plan.id}.json").read_text())
        with pytest.raises(PlanTamperedError):
            store.get(other)
