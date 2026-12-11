from __future__ import annotations

import dataclasses
import functools
import inspect
import json
import logging
import secrets
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

import papita.mcp as mcp_pkg
from papita.core import context
from papita.mcp import (
    AuditLog,
    ToolClass,
    ToolError,
    ToolResult,
    get_tool_spec,
    tool,
    verify_chain,
)
from papita.mcp._canonical import to_jsonable
from papita.mcp.tools import INTERNAL_ERROR_MESSAGE


def _audit_entries(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class TestPublicApi:
    def test_all_exports_resolve(self) -> None:
        for name in mcp_pkg.__all__:
            assert hasattr(mcp_pkg, name), name

    def test_tool_class_values(self) -> None:
        assert [c.value for c in ToolClass] == ["read", "write", "destructive"]


class TestEnvelope:
    def test_read_success_envelope(self) -> None:
        @tool(ToolClass.READ)
        def list_items(limit: int = 2) -> list[int]:
            """List items.

            Longer text that is not part of the description.
            """
            return list(range(limit))

        env = list_items(limit=3)
        assert env["ok"] is True
        assert env["data"] == [0, 1, 2]
        assert env["warnings"] == []
        assert set(env["meta"]) == {"tool", "tool_class", "duration_ms"}
        assert env["meta"]["tool"] == "list_items"
        assert env["meta"]["tool_class"] == "read"
        assert isinstance(env["meta"]["duration_ms"], int)
        spec = get_tool_spec(list_items)
        assert spec is not None
        assert spec.description == "List items."
        assert not spec.is_async

    def test_tool_result_adds_warnings(self) -> None:
        @tool(ToolClass.READ, name="status", description="Custom")
        def status_impl() -> ToolResult:
            return ToolResult(data={"up": True}, warnings=["partial view"])

        env = status_impl()
        assert env["data"] == {"up": True}
        assert env["warnings"] == ["partial view"]
        assert get_tool_spec(status_impl).description == "Custom"  # type: ignore[union-attr]

    def test_unexpected_error_is_generic_without_stack(self, caplog: pytest.LogCaptureFixture) -> None:
        marker = secrets.token_hex(8)

        @tool(ToolClass.READ)
        def explode() -> None:
            raise RuntimeError(f"db password {marker}")

        with caplog.at_level(logging.DEBUG, logger="papita.mcp.tools"):
            env = explode()
        assert env["ok"] is False
        assert env["error"] == {"code": "INTERNAL_ERROR", "message": INTERNAL_ERROR_MESSAGE}
        assert set(env) == {"ok", "error", "warnings", "meta"}
        rendered = json.dumps(env)
        assert marker not in rendered
        assert "Traceback" not in rendered
        assert marker not in caplog.text
        assert all(r.exc_info is None for r in caplog.records)
        assert caplog.records[0].error_type == "RuntimeError"  # type: ignore[attr-defined]

    def test_platform_error_maps_code_and_message(self) -> None:
        @tool(ToolClass.READ)
        def fails() -> None:
            raise ToolError("upstream said no", code="UPSTREAM_REFUSED")

        env = fails()
        assert env["error"] == {"code": "UPSTREAM_REFUSED", "message": "upstream said no"}

    def test_output_redaction_default_and_opt_out(self) -> None:
        value = secrets.token_urlsafe(16)

        @tool(ToolClass.READ)
        def creds() -> dict[str, str]:
            return {"api_token": value, "name": "svc"}

        @tool(ToolClass.READ, redact_output=False)
        def raw_creds() -> dict[str, str]:
            return {"api_token": value}

        assert creds()["data"] == {"api_token": "[REDACTED]", "name": "svc"}
        assert raw_creds()["data"] == {"api_token": value}

    def test_non_json_results_are_converted(self) -> None:
        class Opaque:
            pass

        @tool(ToolClass.READ)
        def odd() -> dict[str, Any]:
            return {"obj": Opaque(), "items": {3, 1}, "blob": b"abc", "nan": float("nan")}

        assert odd()["data"] == {"obj": "<Opaque>", "items": [1, 3], "blob": "<bytes:3>", "nan": "nan"}

    def test_dataclass_model_and_depth_conversion(self) -> None:
        @dataclasses.dataclass
        class Row:
            id: int
            kind: ToolClass

        class Model(BaseModel):
            name: str

        deep: list[Any] = []
        cursor = deep
        for _ in range(40):
            child: list[Any] = []
            cursor.append(child)
            cursor = child

        assert to_jsonable(Row(1, ToolClass.READ)) == {"id": 1, "kind": "read"}
        assert to_jsonable(Model(name="n")) == {"name": "n"}
        assert "[TRUNCATED]" in json.dumps(to_jsonable(deep))

    def test_binding_errors_become_invalid_arguments(self) -> None:
        @tool(ToolClass.READ)
        def needs(target: str) -> str:
            return target

        missing = needs()
        assert missing["error"]["code"] == "INVALID_ARGUMENTS"
        extra = needs(target="a", confirm=True)
        assert extra["error"]["code"] == "INVALID_ARGUMENTS"


class TestWriteGate:
    def test_requires_confirm(self) -> None:
        calls: list[str] = []

        @tool(ToolClass.WRITE)
        def set_label(target: str) -> str:
            calls.append(target)
            return target

        refused = set_label(target="a")
        assert refused["ok"] is False
        assert refused["error"]["code"] == "CONFIRMATION_REQUIRED"
        assert refused["meta"]["tool_class"] == "write"
        assert set_label(target="a", confirm=False)["error"]["code"] == "CONFIRMATION_REQUIRED"
        assert calls == []
        ok = set_label(target="a", confirm=True)
        assert ok["ok"] is True
        assert calls == ["a"]

    def test_confirm_must_be_bool(self) -> None:
        @tool(ToolClass.WRITE)
        def set_label(target: str) -> str:
            return target

        assert set_label(target="a", confirm="yes")["error"]["code"] == "INVALID_ARGUMENTS"

    def test_signature_exposes_confirm_only(self) -> None:
        @tool(ToolClass.WRITE)
        def set_label(target: str, **extra: Any) -> str:
            return target

        params = inspect.signature(set_label).parameters
        assert list(params) == ["target", "confirm", "extra"]
        assert params["confirm"].kind is inspect.Parameter.KEYWORD_ONLY
        assert params["confirm"].default is False

    def test_declared_gate_is_passed_through(self) -> None:
        seen: list[bool] = []

        @tool(ToolClass.WRITE)
        def set_label(target: str, *, confirm: bool = False) -> str:
            seen.append(confirm)
            return target

        assert set_label(target="a", confirm=True)["ok"] is True
        assert seen == [True]


class TestDestructiveGate:
    def test_requires_confirm_and_reason(self) -> None:
        calls: list[str] = []

        @tool(ToolClass.DESTRUCTIVE)
        def wipe(target: str) -> dict[str, str]:
            calls.append(target)
            return {"wiped": target}

        assert wipe(target="a")["error"]["code"] == "CONFIRMATION_REQUIRED"
        assert wipe(target="a", confirm=True)["error"]["code"] == "REASON_REQUIRED"
        assert wipe(target="a", confirm=True, reason="   \n ")["error"]["code"] == "REASON_REQUIRED"
        assert wipe(target="a", confirm=True, reason=5)["error"]["code"] == "INVALID_ARGUMENTS"
        assert calls == []
        env = wipe(target="a", confirm=True, reason="  disk   replaced ")
        assert env["ok"] is True
        assert env["meta"]["tool_class"] == "destructive"
        assert calls == ["a"]

    def test_reason_length_is_bounded(self) -> None:
        @tool(ToolClass.DESTRUCTIVE, max_reason_length=10)
        def wipe(target: str) -> str:
            return target

        env = wipe(target="a", confirm=True, reason="x" * 11)
        assert env["error"]["code"] == "INVALID_ARGUMENTS"

    def test_plan_only_default_plan_does_not_act(self) -> None:
        calls: list[str] = []
        secret_value = secrets.token_urlsafe(12)

        @tool(ToolClass.DESTRUCTIVE)
        def wipe(target: str, password: str = "") -> str:
            calls.append(target)
            return target

        env = wipe(target="a", password=secret_value, plan_only=True, reason="check")
        assert env["ok"] is True
        assert env["meta"]["plan_only"] is True
        assert env["data"] == {
            "tool": "wipe",
            "args": {"target": "a", "password": "[REDACTED]"},
            "reason": "check",
            "action_taken": False,
        }
        assert calls == []
        assert secret_value not in json.dumps(env)

    def test_plan_only_uses_planner(self) -> None:
        def planner(target: str) -> dict[str, Any]:
            return {"would_delete": [target]}

        @tool(ToolClass.DESTRUCTIVE, planner=planner)
        def wipe(target: str) -> str:
            raise AssertionError("must not run")

        assert wipe(target="a", plan_only=True)["data"] == {"would_delete": ["a"]}

    def test_var_keyword_arguments_are_flattened_for_planner_and_plan(self) -> None:
        seen: list[dict[str, Any]] = []

        def planner(target: str, **options: Any) -> dict[str, Any]:
            seen.append({"target": target, **options})
            return {"would_delete": [target]}

        @tool(ToolClass.DESTRUCTIVE, planner=planner)
        def wipe(target: str, **options: Any) -> str:
            raise AssertionError("must not run")

        @tool(ToolClass.DESTRUCTIVE)
        def purge(target: str, **options: Any) -> str:
            raise AssertionError("must not run")

        assert wipe(target="a", force=True, depth=2, plan_only=True)["ok"] is True
        assert seen == [{"target": "a", "force": True, "depth": 2}]
        data = purge(target="b", force=True, plan_only=True)["data"]
        assert data["args"] == {"target": "b", "force": True}

    def test_var_keyword_cannot_shadow_a_positional_only_parameter(self) -> None:
        calls: list[tuple[str, dict[str, Any]]] = []

        @tool(ToolClass.DESTRUCTIVE)
        def wipe(target: str, /, **options: Any) -> str:
            calls.append((target, options))
            return target

        clash = wipe("a", target="b", confirm=True, reason="cleanup", plan_only=True)
        assert clash["ok"] is False
        assert clash["error"]["code"] == "INVALID_ARGUMENTS"
        assert "target" in clash["error"]["message"]
        refused = wipe("a", target="b", confirm=True, reason="cleanup")
        assert refused["error"]["code"] == "INVALID_ARGUMENTS"
        assert calls == []
        assert wipe("a", force=True, plan_only=True)["data"]["args"] == {"target": "a", "force": True}

    def test_plan_only_passed_to_tool_that_declares_it(self) -> None:
        @tool(ToolClass.DESTRUCTIVE)
        def wipe(target: str, *, plan_only: bool = False) -> dict[str, Any]:
            return {"target": target, "dry_run": plan_only}

        assert wipe(target="a", plan_only=True)["data"] == {"target": "a", "dry_run": True}

    def test_plan_only_must_be_bool(self) -> None:
        @tool(ToolClass.DESTRUCTIVE)
        def wipe(target: str) -> str:
            return target

        assert wipe(target="a", plan_only="true")["error"]["code"] == "INVALID_ARGUMENTS"

    def test_signature_has_all_gates(self) -> None:
        @tool(ToolClass.DESTRUCTIVE)
        def wipe(target: str) -> str:
            return target

        params = inspect.signature(wipe).parameters
        assert list(params) == ["target", "confirm", "reason", "plan_only"]
        assert all(
            params[g].kind is inspect.Parameter.KEYWORD_ONLY for g in ("confirm", "reason", "plan_only")
        )
        assert "confirm" in wipe.__annotations__


class TestDecoratorValidation:
    def test_rejects_bad_configuration(self) -> None:
        with pytest.raises(TypeError):
            tool("read")  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            tool(ToolClass.WRITE, planner=lambda: None)
        with pytest.raises(ValueError):
            tool(ToolClass.READ, name="Bad-Name")(lambda: None)

        async def planner() -> None:
            return None

        def sync_tool() -> None:
            return None

        with pytest.raises(TypeError):
            tool(ToolClass.DESTRUCTIVE, planner=planner)(sync_tool)

    def test_get_tool_spec_unwraps_partial(self) -> None:
        @tool(ToolClass.READ)
        def echo(value: int) -> int:
            return value

        bound = functools.partial(echo, value=1)
        assert get_tool_spec(bound) == get_tool_spec(echo)
        assert get_tool_spec(lambda: None) is None
        assert bound()["data"] == 1


class TestAsyncTools:
    async def test_async_success_and_failure(self) -> None:
        @tool(ToolClass.READ)
        async def fetch() -> int:
            return 7

        @tool(ToolClass.READ)
        async def broken() -> int:
            raise ValueError("nope")

        assert (await fetch())["data"] == 7
        assert get_tool_spec(fetch).is_async  # type: ignore[union-attr]
        assert (await broken())["error"]["code"] == "INTERNAL_ERROR"

    async def test_async_gates_and_planner(self) -> None:
        async def planner(target: str) -> dict[str, str]:
            return {"plan": target}

        @tool(ToolClass.DESTRUCTIVE, planner=planner)
        async def wipe(target: str) -> str:
            return target

        assert (await wipe(target="a"))["error"]["code"] == "CONFIRMATION_REQUIRED"
        assert (await wipe(target="a", plan_only=True))["data"] == {"plan": "a"}
        assert (await wipe(target="a", confirm=True, reason="r"))["data"] == "a"


class FlakyAudit(AuditLog):
    """Fails on the given 1-based append calls."""

    def __init__(self, path: Path, fail_on: set[int]) -> None:
        super().__init__(path, fsync=False)
        self.calls = 0
        self.fail_on = fail_on

    def append(self, **kwargs: Any) -> dict[str, Any]:
        self.calls += 1
        if self.calls in self.fail_on:
            raise OSError(f"disk full at {self.path}")
        return super().append(**kwargs)


class TestAuditIntegration:
    def test_write_records_started_and_ok(self, tmp_path: Path) -> None:
        log = AuditLog(tmp_path / "audit.jsonl", fsync=False)

        @tool(ToolClass.DESTRUCTIVE, audit=log, actor=lambda: "user@example.com")
        def wipe(target: str, api_key: str = "") -> str:
            return target

        key = secrets.token_urlsafe(12)
        assert wipe(target="a", api_key=key, confirm=True, reason="maintenance")["ok"] is True
        entries = _audit_entries(log.path)
        assert [e["outcome"] for e in entries] == ["started", "ok"]
        assert entries[0]["actor"] == "user@example.com"
        assert entries[0]["args"] == {"target": "a", "api_key": "[REDACTED]"}
        assert entries[0]["detail"] == {"reason": "maintenance"}
        assert key not in log.path.read_text(encoding="utf-8")
        assert verify_chain(log.path)

    def test_refused_error_and_planned_outcomes(self, tmp_path: Path) -> None:
        log = AuditLog(tmp_path / "audit.jsonl", fsync=False)

        @tool(ToolClass.DESTRUCTIVE, audit=log)
        def wipe(target: str) -> str:
            raise ToolError("busy", code="BUSY")

        with context.bind(principal_id="principal-1"):
            wipe(target="a")
            wipe(target="a", plan_only=True)
            wipe(target="a", confirm=True, reason="r")
        entries = _audit_entries(log.path)
        assert [e["outcome"] for e in entries] == ["refused", "planned", "started", "error"]
        assert entries[0]["detail"]["error_code"] == "CONFIRMATION_REQUIRED"
        assert entries[-1]["detail"]["error_code"] == "BUSY"
        assert {e["actor"] for e in entries} == {"principal-1"}

    def test_read_tools_are_not_audited(self, tmp_path: Path) -> None:
        log = AuditLog(tmp_path / "audit.jsonl", fsync=False)

        @tool(ToolClass.READ, audit=log)
        def peek() -> int:
            return 1

        assert peek()["ok"] is True
        assert not log.path.exists()

    def test_default_actor_is_unknown(self, tmp_path: Path) -> None:
        log = AuditLog(tmp_path / "audit.jsonl", fsync=False)

        @tool(ToolClass.WRITE, audit=log)
        def touch() -> None:
            return None

        touch(confirm=True)
        assert _audit_entries(log.path)[0]["actor"] == "unknown"

    def test_unwritable_audit_refuses_the_call(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        log = FlakyAudit(tmp_path / "audit.jsonl", fail_on={1})
        calls: list[int] = []

        @tool(ToolClass.WRITE, audit=log)
        def touch() -> None:
            calls.append(1)

        with caplog.at_level(logging.ERROR, logger="papita.mcp.tools"):
            env = touch(confirm=True)
        assert env["error"]["code"] == "AUDIT_UNAVAILABLE"
        assert calls == []
        assert str(tmp_path) not in caplog.text
        assert all(r.exc_info is None for r in caplog.records)
        assert caplog.records[0].error_type == "OSError"  # type: ignore[attr-defined]

    def test_audit_failure_after_success_becomes_warning(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        log = FlakyAudit(tmp_path / "audit.jsonl", fail_on={2})

        @tool(ToolClass.WRITE, audit=log)
        def touch() -> str:
            return "done"

        with caplog.at_level(logging.ERROR, logger="papita.mcp.tools"):
            env = touch(confirm=True)
        assert env["ok"] is True
        assert env["warnings"] == ["The audit log could not be written for this call."]
        assert str(tmp_path) not in caplog.text
        assert all(r.exc_info is None for r in caplog.records)
