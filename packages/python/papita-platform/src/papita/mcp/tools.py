"""Tool classification, the result envelope and the confirm/reason/plan-only gates.

Every decorated tool returns an envelope instead of raising::

    {"ok": True,  "data": ..., "warnings": [...], "meta": {"tool", "tool_class", "duration_ms"}}
    {"ok": False, "error": {"code", "message"}, "warnings": [...], "meta": {...}}

Gates by class:

* ``READ``: no gate.
* ``WRITE``: ``confirm=True`` is required.
* ``DESTRUCTIVE``: ``confirm=True`` and a non-empty ``reason`` are required;
  ``plan_only=True`` returns the plan without acting (no confirmation needed).

Gate parameters are added to the public signature as keyword-only arguments (so MCP clients
see them in the tool schema) and are stripped before the call unless the implementation
declares them itself. Plain exceptions become ``INTERNAL_ERROR`` with a generic message;
raise a :class:`~papita.core.errors.PlatformError` (e.g. :class:`~papita.mcp.errors.ToolError`)
to return a specific code and message.
"""

from __future__ import annotations

import functools
import inspect
import logging
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from papita.core import context
from papita.core.errors import PlatformError
from papita.mcp._canonical import to_jsonable
from papita.mcp.audit import AuditLog
from papita.mcp.errors import (
    AuditUnavailableError,
    ConfirmationRequiredError,
    InvalidArgumentsError,
    ReasonRequiredError,
)
from papita.mcp.redaction import redact

logger = logging.getLogger("papita.mcp.tools")

TOOL_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
INTERNAL_ERROR_MESSAGE = "The tool failed unexpectedly; see the server logs."
TOOL_ATTRIBUTE = "__papita_tool__"


class ToolClass(StrEnum):
    """Safety class of a tool; serialized as ``meta.tool_class``."""

    READ = "read"
    WRITE = "write"
    DESTRUCTIVE = "destructive"


_GATES: dict[ToolClass, tuple[str, ...]] = {
    ToolClass.READ: (),
    ToolClass.WRITE: ("confirm",),
    ToolClass.DESTRUCTIVE: ("confirm", "reason", "plan_only"),
}
_GATE_PARAMS: dict[str, inspect.Parameter] = {
    "confirm": inspect.Parameter("confirm", inspect.Parameter.KEYWORD_ONLY, default=False, annotation=bool),
    "reason": inspect.Parameter(
        "reason", inspect.Parameter.KEYWORD_ONLY, default=None, annotation=str | None
    ),
    "plan_only": inspect.Parameter(
        "plan_only", inspect.Parameter.KEYWORD_ONLY, default=False, annotation=bool
    ),
}


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """Metadata recorded by :func:`tool`."""

    name: str
    tool_class: ToolClass
    description: str
    is_async: bool


@dataclass(frozen=True, slots=True)
class ToolResult:
    """Optional return type for tools that want to add envelope warnings."""

    data: Any
    warnings: Sequence[str] = field(default_factory=tuple)


def get_tool_spec(fn: object) -> ToolSpec | None:
    """The :class:`ToolSpec` of a decorated tool (``functools.partial`` is unwrapped)."""
    while isinstance(fn, functools.partial):
        fn = fn.func
    spec = getattr(fn, TOOL_ATTRIBUTE, None)
    return spec if isinstance(spec, ToolSpec) else None


def ok_envelope(
    spec: ToolSpec,
    data: Any,
    *,
    duration_ms: int,
    warnings: Sequence[str] = (),
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Success envelope."""
    return {
        "ok": True,
        "data": data,
        "warnings": list(warnings),
        "meta": {
            "tool": spec.name,
            "tool_class": spec.tool_class.value,
            "duration_ms": duration_ms,
            **(meta or {}),
        },
    }


def error_envelope(
    spec: ToolSpec,
    code: str,
    message: str,
    *,
    duration_ms: int,
    warnings: Sequence[str] = (),
) -> dict[str, Any]:
    """Failure envelope; never carries a stack trace."""
    return {
        "ok": False,
        "error": {"code": code, "message": message},
        "warnings": list(warnings),
        "meta": {"tool": spec.name, "tool_class": spec.tool_class.value, "duration_ms": duration_ms},
    }


def _default_actor() -> str:
    return context.principal_id_var.get() or "unknown"


def _flag(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise InvalidArgumentsError(f"{name} must be a boolean")
    return value


def _reason(value: object, max_length: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise InvalidArgumentsError("reason must be a string")
    cleaned = " ".join(value.split())
    if len(cleaned) > max_length:
        raise InvalidArgumentsError(f"reason must be at most {max_length} characters")
    return cleaned or None


@dataclass(slots=True)
class _Runtime:
    spec: ToolSpec
    func: Callable[..., Any]
    signature: inspect.Signature
    gates: tuple[str, ...]
    passthrough: frozenset[str]
    planner: Callable[..., Any] | None
    audit: AuditLog | None
    actor: Callable[[], str]
    redact_output: bool
    max_reason_length: int


class _Invocation:
    """One call of a decorated tool; shared by the sync and async wrappers."""

    def __init__(self, rt: _Runtime, args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
        self.rt = rt
        self.started = time.perf_counter()
        self.raw_args = args
        self.raw_kwargs = kwargs
        self.call_args: tuple[Any, ...] = ()
        self.call_kwargs: dict[str, Any] = {}
        self.audit_args: dict[str, Any] = {}
        self.reason: str | None = None
        self.planning = False
        self.mutating = rt.spec.tool_class is not ToolClass.READ
        self.warnings: list[str] = []

    def _ms(self) -> int:
        return int((time.perf_counter() - self.started) * 1000)

    def _bind(self) -> tuple[bool, bool]:
        """Split off the gate parameters and bind the rest; returns ``(confirm, plan_only)``.

        Raises:
            InvalidArgumentsError: Malformed gate values or a signature mismatch.
        """
        kwargs = dict(self.raw_kwargs)
        gates: dict[str, Any] = {}
        for name in self.rt.gates:
            if name in kwargs:
                gates[name] = kwargs[name] if name in self.rt.passthrough else kwargs.pop(name)
        confirm = _flag(gates.get("confirm", False), "confirm")
        plan_only = _flag(gates.get("plan_only", False), "plan_only")
        self.reason = _reason(gates.get("reason"), self.rt.max_reason_length)
        try:
            bound = self.rt.signature.bind(*self.raw_args, **kwargs)
        except TypeError as exc:
            # Binding errors name parameters only, never argument values.
            raise InvalidArgumentsError(str(exc)) from exc
        self.call_args, self.call_kwargs = bound.args, bound.kwargs
        arguments = dict(bound.arguments)
        for param in self.rt.signature.parameters.values():
            if param.kind is not inspect.Parameter.VAR_KEYWORD:
                continue
            extra = arguments.pop(param.name, {})
            clashes = sorted(set(extra) & set(arguments))
            if clashes:
                raise InvalidArgumentsError(
                    f"keyword arguments clash with other parameters: {', '.join(clashes)}"
                )
            arguments.update(extra)
        self.audit_args = {k: v for k, v in arguments.items() if k not in _GATE_PARAMS}
        return confirm, plan_only

    def _gate_error(self, confirm: bool) -> PlatformError | None:
        """The refusal for a mutating call that is not planning, if any."""
        if not confirm:
            return ConfirmationRequiredError()
        if self.rt.spec.tool_class is ToolClass.DESTRUCTIVE and self.reason is None:
            return ReasonRequiredError()
        return None

    def begin(self) -> dict[str, Any] | None:
        """Validate arguments and gates; return an envelope to short-circuit, else ``None``."""
        try:
            confirm, plan_only = self._bind()
        except InvalidArgumentsError as exc:
            return self.fail(exc, outcome="refused")
        if not self.mutating:
            return None
        if plan_only and self.rt.spec.tool_class is ToolClass.DESTRUCTIVE:
            self.planning = True
            return None
        refusal = self._gate_error(confirm)
        if refusal is not None:
            return self.fail(refusal, outcome="refused")
        failure = self._try_audit("started")
        if failure is not None:
            # Fail closed; only the exception type is logged so paths and arguments stay private.
            logger.error(
                "audit write failed; refusing tool", extra={"tool": self.rt.spec.name, "error_type": failure}
            )
            return self.fail(AuditUnavailableError(), outcome=None)
        return None

    def target(self) -> Callable[[], Any] | None:
        """What to call: the planner, the tool itself, or ``None`` for the default plan."""
        if not self.planning:
            return lambda: self.rt.func(*self.call_args, **self.call_kwargs)
        if self.rt.planner is not None:
            planner = self.rt.planner
            return lambda: planner(**self.audit_args)
        if "plan_only" in self.rt.passthrough:
            return lambda: self.rt.func(*self.call_args, **self.call_kwargs)
        return None

    def default_plan(self) -> dict[str, Any]:
        """Plan returned when the tool has neither a planner nor a ``plan_only`` parameter."""
        return {
            "tool": self.rt.spec.name,
            "args": redact(to_jsonable(self.audit_args)),
            "reason": self.reason,
            "action_taken": False,
        }

    def _audit(self, outcome: str, error_code: str | None = None) -> None:
        if self.rt.audit is None:
            return
        detail: dict[str, Any] = {"reason": self.reason}
        if error_code is not None:
            detail["error_code"] = error_code
        self.rt.audit.append(
            actor=self.rt.actor(),
            tool=self.rt.spec.name,
            tool_class=self.rt.spec.tool_class.value,
            args=self.audit_args,
            outcome=outcome,
            detail=detail,
        )

    def _try_audit(self, outcome: str, error_code: str | None = None) -> str | None:
        """Write an audit entry; on failure return the exception type name instead of raising."""
        try:
            self._audit(outcome, error_code)
        except Exception as exc:  # noqa: BLE001 - callers decide; only the type name leaves here
            return type(exc).__name__
        return None

    def _audit_best_effort(self, outcome: str, error_code: str | None = None) -> None:
        if not self.mutating or self.rt.audit is None:
            return
        failure = self._try_audit(outcome, error_code)
        if failure is not None:
            # The action already happened, so surface the gap as a warning instead of failing.
            logger.error("audit write failed", extra={"tool": self.rt.spec.name, "error_type": failure})
            self.warnings.append("The audit log could not be written for this call.")

    def succeed(self, result: Any) -> dict[str, Any]:
        """Wrap a return value in the success envelope."""
        if isinstance(result, ToolResult):
            self.warnings.extend(str(w) for w in result.warnings)
            result = result.data
        data = to_jsonable(result)
        if self.rt.redact_output:
            data = redact(data)
        self._audit_best_effort("planned" if self.planning else "ok")
        meta = {"plan_only": True} if self.planning else None
        return ok_envelope(self.rt.spec, data, duration_ms=self._ms(), warnings=self.warnings, meta=meta)

    def fail(self, exc: Exception, *, outcome: str | None = "error") -> dict[str, Any]:
        """Wrap an exception in the error envelope."""
        if isinstance(exc, PlatformError):
            code, message = exc.code, exc.public_message
        else:
            code, message = "INTERNAL_ERROR", INTERNAL_ERROR_MESSAGE
            logger.warning(
                "tool raised an unexpected error",
                extra={
                    "tool": self.rt.spec.name,
                    "tool_class": self.rt.spec.tool_class.value,
                    "error_type": type(exc).__name__,
                },
            )
        if outcome is not None:
            self._audit_best_effort(outcome, code)
        return error_envelope(self.rt.spec, code, message, duration_ms=self._ms(), warnings=self.warnings)


def _public_signature(func: Callable[..., Any], gates: Sequence[str]) -> inspect.Signature:
    try:
        sig = inspect.signature(func, eval_str=True)
    except (NameError, TypeError):
        sig = inspect.signature(func)
    params = list(sig.parameters.values())
    extra = [_GATE_PARAMS[g] for g in gates if g not in sig.parameters]
    var_kw = [p for p in params if p.kind is inspect.Parameter.VAR_KEYWORD]
    regular = [p for p in params if p.kind is not inspect.Parameter.VAR_KEYWORD]
    return sig.replace(parameters=[*regular, *extra, *var_kw], return_annotation=dict[str, Any])


def tool(
    tool_class: ToolClass,
    *,
    name: str | None = None,
    description: str | None = None,
    planner: Callable[..., Any] | None = None,
    audit: AuditLog | None = None,
    actor: Callable[[], str] | None = None,
    redact_output: bool = True,
    max_reason_length: int = 500,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Classify a tool and wrap it in the envelope and safety gates.

    Args:
        tool_class: Safety class; decides which gates apply.
        name: Tool name (``[a-z][a-z0-9_]{0,63}``); defaults to the function name.
        description: Defaults to the first paragraph of the docstring.
        planner: DESTRUCTIVE only: called with the tool's non-gate arguments as keywords when
            ``plan_only=True``; its return value becomes ``data``. Without a planner, a tool that
            declares ``plan_only`` is called with it, otherwise a generic plan is returned.
        audit: When given, WRITE/DESTRUCTIVE calls are recorded (``started`` before acting,
            then ``ok``/``error``/``refused``/``planned``). If the ``started`` entry cannot be
            written the call is refused.
        actor: Returns the actor recorded in the audit log; defaults to the bound principal id.
        redact_output: Redact secrets from ``data`` (default on).
        max_reason_length: Upper bound for ``reason``.
    """
    if not isinstance(tool_class, ToolClass):
        raise TypeError("tool_class must be a ToolClass")
    if planner is not None and tool_class is not ToolClass.DESTRUCTIVE:
        raise ValueError("planner is only supported for DESTRUCTIVE tools")

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        tool_name = name or func.__name__
        if not TOOL_NAME_PATTERN.fullmatch(tool_name):
            raise ValueError(f"invalid tool name {tool_name!r}; use [a-z][a-z0-9_]{{0,63}}")
        is_async = inspect.iscoroutinefunction(func)
        if planner is not None and inspect.iscoroutinefunction(planner) and not is_async:
            raise TypeError("an async planner requires an async tool")
        doc = inspect.getdoc(func) or ""
        spec = ToolSpec(
            name=tool_name,
            tool_class=tool_class,
            description=description or doc.split("\n\n", 1)[0].strip() or tool_name,
            is_async=is_async,
        )
        gates = _GATES[tool_class]
        own_sig = inspect.signature(func)
        rt = _Runtime(
            spec=spec,
            func=func,
            signature=own_sig,
            gates=gates,
            passthrough=frozenset(g for g in gates if g in own_sig.parameters),
            planner=planner,
            audit=audit,
            actor=actor or _default_actor,
            redact_output=redact_output,
            max_reason_length=max_reason_length,
        )

        if is_async:

            @functools.wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
                inv = _Invocation(rt, args, kwargs)
                early = inv.begin()
                if early is not None:
                    return early
                call = inv.target()
                try:
                    result = inv.default_plan() if call is None else call()
                    if inspect.isawaitable(result):
                        result = await result
                except Exception as exc:  # noqa: BLE001 - converted to the error envelope
                    return inv.fail(exc)
                return inv.succeed(result)

            wrapper: Callable[..., Any] = async_wrapper
        else:

            @functools.wraps(func)
            def sync_wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
                inv = _Invocation(rt, args, kwargs)
                early = inv.begin()
                if early is not None:
                    return early
                call = inv.target()
                try:
                    result = inv.default_plan() if call is None else call()
                except Exception as exc:  # noqa: BLE001 - converted to the error envelope
                    return inv.fail(exc)
                return inv.succeed(result)

            wrapper = sync_wrapper

        public = _public_signature(func, gates)
        wrapper.__signature__ = public  # type: ignore[attr-defined]
        wrapper.__annotations__ = {
            **{p.name: p.annotation for p in public.parameters.values() if p.annotation is not p.empty},
            "return": dict[str, Any],
        }
        wrapper.__doc__ = func.__doc__ or spec.description
        setattr(wrapper, TOOL_ATTRIBUTE, spec)
        return wrapper

    return decorator


ToolFunction = Callable[..., dict[str, Any] | Awaitable[dict[str, Any]]]
"""Shape of a decorated tool: returns the envelope (awaitable for async tools)."""
