from __future__ import annotations

import functools
import sys
from typing import Any

import pytest

from papita.core._optional import MissingExtraError
from papita.mcp import ToolClass, ToolError, run_smoke, run_smoke_async, tool
from papita.mcp.tools import TOOL_ATTRIBUTE, ToolSpec


@tool(ToolClass.READ)
def check_up() -> str:
    return "up"


@tool(ToolClass.READ)
def check_down() -> None:
    raise ToolError("backend unreachable", code="UNREACHABLE")


@tool(ToolClass.READ)
def check_value(expected: int) -> int:
    return expected


@tool(ToolClass.READ)
async def check_async() -> str:
    return "async-up"


@tool(ToolClass.WRITE)
def write_thing() -> None:
    raise AssertionError("must never run")


@tool(ToolClass.DESTRUCTIVE)
def destroy_thing() -> None:
    raise AssertionError("must never run")


class TestSmoke:
    def test_reports_pass_and_fail(self) -> None:
        env = run_smoke([check_up, check_down, functools.partial(check_value, expected=3)])
        assert env["ok"] is True
        assert env["meta"]["tool"] == "smoke_tests"
        assert env["meta"]["tool_class"] == "read"
        data = env["data"]
        assert data["all_passed"] is False
        assert data["summary"] == {"total": 3, "passed": 2, "failed": 1}
        assert [c["status"] for c in data["checks"]] == ["pass", "fail", "pass"]
        assert data["checks"][1]["error"] == {"code": "UNREACHABLE", "message": "backend unreachable"}
        assert env["warnings"] == ["1 smoke check(s) failed: check_down"]

    def test_all_passed(self) -> None:
        env = run_smoke([check_up], name="lab_smoke")
        assert env["data"]["all_passed"] is True
        assert env["warnings"] == []
        assert env["meta"]["tool"] == "lab_smoke"

    @pytest.mark.parametrize("bad", [write_thing, destroy_thing, lambda: None])
    def test_refuses_non_read_tools_before_running_anything(self, bad: Any) -> None:
        ran: list[int] = []

        @tool(ToolClass.READ)
        def probe() -> None:
            ran.append(1)

        env = run_smoke([probe, bad])
        assert env["ok"] is False
        assert env["error"]["code"] == "TOOL_REFUSED"
        assert ran == []

    def test_sync_runner_refuses_async_checks(self) -> None:
        env = run_smoke([check_async])
        assert env["error"]["code"] == "TOOL_REFUSED"
        assert "run_smoke_async" in env["error"]["message"]

    def test_non_envelope_result_is_a_failure(self) -> None:
        def fake() -> str:
            return "not an envelope"

        setattr(fake, TOOL_ATTRIBUTE, ToolSpec("fake_check", ToolClass.READ, "fake", False))
        env = run_smoke([fake])
        assert env["data"]["checks"][0]["error"]["code"] == "INVALID_RESULT"

    async def test_async_runner(self) -> None:
        env = await run_smoke_async([check_async, check_up])
        assert env["data"]["all_passed"] is True
        refused = await run_smoke_async([check_up, write_thing])
        assert refused["error"]["code"] == "TOOL_REFUSED"


class FakeServer:
    def __init__(self) -> None:
        self.added: list[dict[str, Any]] = []

    def add_tool(self, fn: Any, **kwargs: Any) -> None:
        self.added.append({"fn": fn, **kwargs})


class TestServerAdapter:
    def test_registers_with_annotations(self) -> None:
        pytest.importorskip("mcp.types")
        from papita.mcp.server import register_tools

        server = FakeServer()
        assert register_tools(server, [check_up, destroy_thing]) == ["check_up", "destroy_thing"]
        up, destroy = (entry["annotations"].model_dump(by_alias=True) for entry in server.added)
        assert up["readOnlyHint"] is True
        assert up["destructiveHint"] is False
        assert destroy["destructiveHint"] is True
        assert destroy["idempotentHint"] is False
        assert server.added[0]["description"] == "check_up"

    def test_rejects_undecorated_and_duplicates(self) -> None:
        pytest.importorskip("mcp.types")
        from papita.mcp.server import register_tools

        server = FakeServer()
        with pytest.raises(TypeError):
            register_tools(server, [check_up, lambda: None])
        with pytest.raises(ValueError):
            register_tools(server, [check_up, check_up])
        assert server.added == []

    def test_missing_extra(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from papita.mcp.server import register_tools, tool_annotations

        monkeypatch.setitem(sys.modules, "mcp", None)
        monkeypatch.setitem(sys.modules, "mcp.types", None)
        with pytest.raises(MissingExtraError, match=r"papita-platform\[mcp\]"):
            register_tools(FakeServer(), [check_up])
        with pytest.raises(MissingExtraError):
            tool_annotations(ToolClass.READ)

    async def test_real_server_in_process(self) -> None:
        server_mod = pytest.importorskip("mcp.server.mcpserver")
        from papita.mcp.server import register_tools

        server = server_mod.MCPServer("test")
        register_tools(server, [check_up, destroy_thing])
        listed = {t.name: t for t in await server.list_tools()}
        props = listed["destroy_thing"].input_schema["properties"]
        assert {"confirm", "reason", "plan_only"} <= set(props)
        assert listed["check_up"].annotations.read_only_hint is True
        refused = await server.call_tool("destroy_thing", {})
        assert refused.structured_content["error"]["code"] == "CONFIRMATION_REQUIRED"
        planned = await server.call_tool("destroy_thing", {"plan_only": True})
        assert planned.structured_content["data"]["action_taken"] is False
        ok = await server.call_tool("check_up", {})
        assert ok.structured_content["data"] == "up"
