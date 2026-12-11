"""Alias of :mod:`papita.ai.guard` under the name used by the security baseline (S13)."""

from papita.ai.guard import (
    OutboundPolicy,
    ResolvedTarget,
    blocked_reason,
    build_policy,
    validate_outbound_url,
)

__all__ = [
    "OutboundPolicy",
    "ResolvedTarget",
    "blocked_reason",
    "build_policy",
    "validate_outbound_url",
]
