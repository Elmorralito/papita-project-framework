"""Liveness/readiness endpoints with pluggable, time-boxed checks."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal

import anyio
from fastapi import APIRouter
from fastapi.responses import JSONResponse

logger = logging.getLogger("papita.web.health")

HealthCheck = Callable[[], Awaitable[None] | None]
CheckState = Literal["ok", "fail", "timeout"]


@dataclass(frozen=True, slots=True)
class _Check:
    name: str
    func: HealthCheck
    timeout: float
    critical: bool


@dataclass
class HealthRegistry:
    """Readiness checks; a check passes by returning and fails by raising."""

    _checks: list[_Check] = field(default_factory=list)

    def add(self, name: str, check: HealthCheck, *, timeout: float = 2.0, critical: bool = True) -> None:
        """Register a check; non-critical failures report ``degraded`` but stay ready."""
        self._checks.append(_Check(name, check, timeout, critical))

    async def _run_one(self, check: _Check) -> CheckState:
        try:
            with anyio.fail_after(check.timeout):
                if inspect.iscoroutinefunction(check.func):
                    await check.func()
                else:
                    result = await anyio.to_thread.run_sync(check.func)
                    if inspect.isawaitable(result):
                        await result
        except TimeoutError:
            logger.warning("readiness check timed out", extra={"check": check.name})
            return "timeout"
        except Exception:
            logger.warning("readiness check failed", extra={"check": check.name}, exc_info=True)
            return "fail"
        return "ok"

    async def run(self) -> tuple[str, dict[str, CheckState]]:
        """Run every check; returns overall status and per-check state (no error details)."""
        results: dict[str, CheckState] = {}
        overall = "ok"
        for check in self._checks:
            state = await self._run_one(check)
            results[check.name] = state
            if state != "ok":
                overall = "fail" if check.critical else ("degraded" if overall == "ok" else overall)
        return overall, results


def health_router(registry: HealthRegistry, *, prefix: str = "/health") -> APIRouter:
    """``GET /health/live`` (process up) and ``GET /health/ready`` (dependencies)."""
    router = APIRouter(prefix=prefix, tags=["health"], include_in_schema=False)

    @router.get("/live")
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    @router.get("/ready")
    async def ready() -> JSONResponse:
        overall, checks = await registry.run()
        return JSONResponse(
            {"status": overall, "checks": checks},
            status_code=503 if overall == "fail" else 200,
            headers={"cache-control": "no-store"},
        )

    return router
