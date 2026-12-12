"""Readiness checks for the backing services; each raises when its service is unavailable."""

from __future__ import annotations

from collections.abc import Callable


def always_ready() -> Callable[[], None]:
    """Placeholder check for services without backing stores."""

    def check() -> None:
        return None

    return check
