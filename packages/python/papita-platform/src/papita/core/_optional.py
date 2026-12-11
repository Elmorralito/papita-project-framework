"""Lazy imports for optional extras."""

from __future__ import annotations

import importlib
from types import ModuleType


class MissingExtraError(ImportError):
    """Raised when a subpackage is used without its optional extra installed."""


def require(module: str, *, extra: str) -> ModuleType:
    """Import ``module`` or raise an error naming the extra that provides it."""
    try:
        return importlib.import_module(module)
    except ImportError as exc:
        raise MissingExtraError(
            f"'{module}' is required for this feature; install papita-platform[{extra}]"
        ) from exc
