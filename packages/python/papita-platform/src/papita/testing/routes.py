"""Route-policy assertions (e.g. every unsafe route requires an idempotency key)."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from typing import Any

from papita.core.idempotency import UNSAFE_METHODS


def _dependency_calls(route: Any) -> set[Callable[..., Any]]:
    calls: set[Callable[..., Any]] = set()
    stack = [route.dependant]
    while stack:
        dep = stack.pop()
        if dep.call is not None:
            calls.add(dep.call)
        stack.extend(dep.dependencies)
    return calls


def iter_api_routes(routes: Iterable[Any], prefix: str = "") -> Iterator[tuple[str, Any, set[Any]]]:
    """Yield ``(full_path, APIRoute, include-level dependency callables)``.

    Handles both flattened routers and FastAPI's lazily included routers (>=0.16x),
    which keep the original router plus an include context instead of copying routes.
    """
    from fastapi.routing import APIRoute  # noqa: PLC0415

    for route in routes:
        original = getattr(route, "original_router", None)
        include = getattr(route, "include_context", None)
        if original is not None and include is not None:
            extra = {getattr(d, "dependency", None) for d in getattr(include, "dependencies", ()) or ()}
            for path, child, deps in iter_api_routes(original.routes, prefix + (include.prefix or "")):
                yield path, child, deps | extra
        elif isinstance(route, APIRoute):
            yield prefix + route.path, route, set()


def assert_unsafe_routes_use_dependency(
    app: Any, dependency: Callable[..., Any], *, allow: Iterable[str] = ()
) -> None:
    """Assert every POST/PUT/PATCH/DELETE route depends (transitively) on ``dependency``.

    ``allow`` lists full route path templates exempt from the rule (for example login).
    """
    allowed = set(allow)
    missing = []
    seen = 0
    for path, route, include_deps in iter_api_routes(app.routes):
        seen += 1
        unsafe = set(route.methods or ()) & UNSAFE_METHODS
        if not unsafe or path in allowed:
            continue
        if dependency not in include_deps and dependency not in _dependency_calls(route):
            missing.append(f"{','.join(sorted(unsafe))} {path}")
    if seen == 0:
        raise AssertionError("no API routes found; route discovery is broken for this FastAPI version")
    if missing:
        raise AssertionError(f"routes missing {dependency.__name__}:\n" + "\n".join(sorted(missing)))
