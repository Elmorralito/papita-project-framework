"""Ports the use cases depend on; infrastructure provides the adapters."""

from __future__ import annotations

from typing import Protocol


class Clock(Protocol):
    """Source of the current time, injected so use cases stay testable."""

    def now_iso(self) -> str:
        """Current UTC time in ISO 8601."""
        ...
