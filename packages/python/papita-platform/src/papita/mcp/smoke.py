"""Smoke-test runner: executes READ-only tools and reports pass/fail in the tool envelope.

Every check must be a zero-argument ``@tool(ToolClass.READ)`` function (``functools.partial``
can bind arguments). If any check is WRITE, DESTRUCTIVE or undecorated, nothing runs and an
error envelope with ``TOOL_REFUSED`` is returned.
"""

from __future__ import annotations

import inspect
import time
from collections.abc import Callable, Sequence
from typing import Any

from papita.mcp.errors import ToolRefusedError
from papita.mcp.tools import ToolClass, ToolSpec, error_envelope, get_tool_spec, ok_envelope

SmokeCheck = Callable[[], Any]


def _runner_spec(name: str) -> ToolSpec:
    return ToolSpec(name=name, tool_class=ToolClass.READ, description="smoke test runner", is_async=True)


def _vet(checks: Sequence[SmokeCheck], *, allow_async: bool) -> list[ToolSpec]:
    specs: list[ToolSpec] = []
    refused: list[str] = []
    for check in checks:
        spec = get_tool_spec(check)
        if spec is None or spec.tool_class is not ToolClass.READ:
            refused.append(spec.name if spec is not None else getattr(check, "__name__", "<callable>"))
            continue
        if spec.is_async and not allow_async:
            raise ToolRefusedError(f"check {spec.name!r} is async; use run_smoke_async")
        specs.append(spec)
    if refused:
        raise ToolRefusedError("smoke runs accept READ tools only; refused: " + ", ".join(sorted(refused)))
    return specs


def _record(spec: ToolSpec, envelope: Any, duration_ms: int) -> dict[str, Any]:
    ok = isinstance(envelope, dict) and envelope.get("ok") is True
    entry: dict[str, Any] = {
        "name": spec.name,
        "status": "pass" if ok else "fail",
        "duration_ms": duration_ms,
    }
    if not ok:
        error = envelope.get("error") if isinstance(envelope, dict) else None
        entry["error"] = error if isinstance(error, dict) else {"code": "INVALID_RESULT", "message": ""}
    return entry


def _report(name: str, results: list[dict[str, Any]], started: float) -> dict[str, Any]:
    failed = [r["name"] for r in results if r["status"] != "pass"]
    data = {
        "all_passed": not failed,
        "summary": {"total": len(results), "passed": len(results) - len(failed), "failed": len(failed)},
        "checks": results,
    }
    warnings = [f"{len(failed)} smoke check(s) failed: {', '.join(failed)}"] if failed else []
    return ok_envelope(
        _runner_spec(name), data, duration_ms=int((time.perf_counter() - started) * 1000), warnings=warnings
    )


def _refusal(name: str, exc: ToolRefusedError, started: float) -> dict[str, Any]:
    return error_envelope(
        _runner_spec(name),
        exc.code,
        exc.public_message,
        duration_ms=int((time.perf_counter() - started) * 1000),
    )


def run_smoke(checks: Sequence[SmokeCheck], *, name: str = "smoke_tests") -> dict[str, Any]:
    """Run synchronous READ checks in order; ``data.all_passed`` tells whether all succeeded."""
    started = time.perf_counter()
    try:
        specs = _vet(checks, allow_async=False)
    except ToolRefusedError as exc:
        return _refusal(name, exc, started)
    results = []
    for spec, check in zip(specs, checks, strict=True):
        t0 = time.perf_counter()
        envelope = check()
        results.append(_record(spec, envelope, int((time.perf_counter() - t0) * 1000)))
    return _report(name, results, started)


async def run_smoke_async(checks: Sequence[SmokeCheck], *, name: str = "smoke_tests") -> dict[str, Any]:
    """Like :func:`run_smoke` but also accepts async READ checks."""
    started = time.perf_counter()
    try:
        specs = _vet(checks, allow_async=True)
    except ToolRefusedError as exc:
        return _refusal(name, exc, started)
    results = []
    for spec, check in zip(specs, checks, strict=True):
        t0 = time.perf_counter()
        envelope = check()
        if inspect.isawaitable(envelope):
            envelope = await envelope
        results.append(_record(spec, envelope, int((time.perf_counter() - t0) * 1000)))
    return _report(name, results, started)
