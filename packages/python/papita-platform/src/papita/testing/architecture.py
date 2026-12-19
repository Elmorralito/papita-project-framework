"""AST-based import-boundary assertions for hexagonal layering (ADR-0003)."""

from __future__ import annotations

import ast
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ImportViolation:
    """A forbidden import found in a source file."""

    path: Path
    line: int
    module: str
    rule: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line} imports {self.module} ({self.rule})"


def _imports(path: Path, package: str | None) -> Iterable[tuple[int, tuple[str, ...]]]:
    """Yield ``(line, candidates)`` per import; any candidate may match a banned module.

    ``from pkg import name`` may import the submodule ``pkg.name``, so both are candidates.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, (alias.name,)
        elif isinstance(node, ast.ImportFrom):
            if node.level and package:
                base = package.rsplit(".", node.level - 1)[0] if node.level > 1 else package
                module = f"{base}.{node.module}" if node.module else base
            elif node.module:
                module = node.module
            else:
                continue
            names = tuple(f"{module}.{alias.name}" for alias in node.names if alias.name != "*")
            yield node.lineno, (module, *names)


def _module_package(root: Path, path: Path, root_package: str) -> str:
    rel = path.relative_to(root).with_suffix("")
    return ".".join([root_package, *rel.parts][:-1])


def _matches(module: str, prefixes: Iterable[str]) -> bool:
    return any(module == p or module.startswith(p + ".") for p in prefixes)


def _scan(
    root: Path, root_package: str, forbidden: Mapping[str, Iterable[str]]
) -> tuple[list[ImportViolation], dict[str, int]]:
    violations: list[ImportViolation] = []
    scanned: dict[str, int] = {}
    for layer, banned_modules in forbidden.items():
        banned = tuple(banned_modules)
        layer_dir = root / layer.replace(".", "/")
        scanned[layer] = 0
        for path in sorted(layer_dir.rglob("*.py")):
            scanned[layer] += 1
            package = _module_package(root, path, root_package)
            for line, candidates in _imports(path, package):
                module = next((m for m in candidates if _matches(m, banned)), None)
                if module is not None:
                    violations.append(ImportViolation(path, line, module, f"{layer} must not import it"))
    return violations, scanned


def find_import_violations(
    root: Path, root_package: str, forbidden: Mapping[str, Iterable[str]]
) -> list[ImportViolation]:
    """Return imports of ``forbidden[layer]`` modules from files under ``root/<layer>``."""
    return _scan(root, root_package, forbidden)[0]


def assert_no_imports(root: Path, root_package: str, forbidden: Mapping[str, Iterable[str]]) -> None:
    """Fail with every violation listed when a layer imports something it must not.

    Also fails, listing each one, when a layer directory holds no Python file: a wrong
    ``root`` or layer name would otherwise make the check pass without inspecting it.
    """
    violations, scanned = _scan(Path(root), root_package, forbidden)
    empty = [layer for layer, count in scanned.items() if not count]
    if empty:
        raise AssertionError(f"no Python files found under {root} for layers {', '.join(empty)}")
    if violations:
        raise AssertionError("import boundary violations:\n" + "\n".join(map(str, violations)))


HEXAGONAL_LAYERS = ("domain", "application", "infrastructure", "presentation")

FRAMEWORK_MODULES = ("fastapi", "starlette", "sqlalchemy", "redis", "httpx", "psycopg", "hatchet_sdk")


def assert_layer_imports(
    root: Path,
    root_package: str,
    *,
    layers: tuple[str, ...] = HEXAGONAL_LAYERS,
    domain_forbidden_extra: Iterable[str] = FRAMEWORK_MODULES,
) -> None:
    """Enforce inward-only dependencies: each layer may import only layers before it.

    ``domain`` additionally may not import frameworks/IO libraries.
    """
    forbidden: dict[str, list[str]] = {}
    for index, layer in enumerate(layers):
        outer = [f"{root_package}.{name}" for name in layers[index + 1 :]]
        if index == 0:
            outer += list(domain_forbidden_extra)
            outer += ["papita.web", "papita.data", "papita.redis", "papita.auth"]
        forbidden[layer] = outer
    assert_no_imports(root, root_package, forbidden)
