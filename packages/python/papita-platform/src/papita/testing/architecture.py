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


def _imports(path: Path, package: str | None) -> Iterable[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.level and package:
                base = package.rsplit(".", node.level - 1)[0] if node.level > 1 else package
                yield node.lineno, f"{base}.{node.module}" if node.module else base
            elif node.module:
                yield node.lineno, node.module


def _module_package(root: Path, path: Path, root_package: str) -> str:
    rel = path.relative_to(root).with_suffix("")
    parts = [root_package, *rel.parts]
    if parts[-1] == "__init__":
        parts.pop()
    else:
        parts.pop()
    return ".".join(parts)


def _matches(module: str, prefixes: Iterable[str]) -> bool:
    return any(module == p or module.startswith(p + ".") for p in prefixes)


def find_import_violations(
    root: Path, root_package: str, forbidden: Mapping[str, Iterable[str]]
) -> list[ImportViolation]:
    """Return imports of ``forbidden[layer]`` modules from files under ``root/<layer>``."""
    violations: list[ImportViolation] = []
    for layer, banned_modules in forbidden.items():
        banned = tuple(banned_modules)
        layer_dir = root / layer.replace(".", "/")
        for path in sorted(layer_dir.rglob("*.py")):
            package = _module_package(root, path, root_package)
            for line, module in _imports(path, package):
                if _matches(module, banned):
                    violations.append(ImportViolation(path, line, module, f"{layer} must not import it"))
    return violations


def assert_no_imports(root: Path, root_package: str, forbidden: Mapping[str, Iterable[str]]) -> None:
    """Fail with every violation listed when a layer imports something it must not."""
    violations = find_import_violations(Path(root), root_package, forbidden)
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
            outer += ["papita.web", "papita.data", "papita.redis"]
        forbidden[layer] = outer
    assert_no_imports(root, root_package, forbidden)
