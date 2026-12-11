"""Register ``@tool`` functions on an MCP server (extra ``mcp``, imported lazily).

Works with any server exposing ``add_tool(fn, name=..., description=..., annotations=...)``:
``mcp.server.mcpserver.MCPServer`` (mcp 2.x) and ``FastMCP`` (mcp 1.x).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from papita.core._optional import require
from papita.mcp.tools import ToolClass, ToolSpec, get_tool_spec


def tool_annotations(tool_class: ToolClass) -> Any:
    """MCP ``ToolAnnotations`` hints for a safety class (hints only; the gates enforce)."""
    types = require("mcp.types", extra="mcp")
    return types.ToolAnnotations(
        readOnlyHint=tool_class is ToolClass.READ,
        destructiveHint=tool_class is ToolClass.DESTRUCTIVE,
        idempotentHint=tool_class is ToolClass.READ,
    )


def register_tools(server: Any, tools: Iterable[Callable[..., Any]]) -> list[str]:
    """Add each decorated tool to ``server``; returns the registered names.

    Raises:
        TypeError: If a function was not decorated with :func:`papita.mcp.tool`.
        ValueError: If two tools share a name.
    """
    require("mcp", extra="mcp")
    pending: list[tuple[Callable[..., Any], ToolSpec]] = []
    for fn in tools:
        spec = get_tool_spec(fn)
        if spec is None:
            raise TypeError(f"{getattr(fn, '__name__', fn)!r} is not a @tool function")
        if any(spec.name == seen.name for _, seen in pending):
            raise ValueError(f"duplicate tool name {spec.name!r}")
        pending.append((fn, spec))
    for fn, spec in pending:
        server.add_tool(
            fn, name=spec.name, description=spec.description, annotations=tool_annotations(spec.tool_class)
        )
    return [spec.name for _, spec in pending]
