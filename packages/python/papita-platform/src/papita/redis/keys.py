"""Validated, environment-scoped Redis key names: ``papita:<app>:<env>:<segment>...``.

Segments are restricted to ``[A-Za-z0-9_.-]`` (1-128 chars). The ``:`` separator is
deliberately *not* allowed inside a segment, so ``tenant("a:b", "c")`` can never alias
``tenant("a", "b:c")`` and a crafted id cannot reach another tenant's keys. Wildcards,
whitespace and newlines are rejected for the same reason. Free-form values (cache keys,
principal ids, client identifiers) go through :func:`digest_segment` first, which also keeps
personal data out of key names.
"""

from __future__ import annotations

import hashlib
import re

SEGMENT_PATTERN = re.compile(r"[A-Za-z0-9_.-]{1,128}")


def validate_segment(segment: str, *, what: str = "segment") -> str:
    """Return ``segment`` if it is a safe key segment, else raise ``ValueError``.

    The offending value is not echoed, since it may be user-controlled or personal data.
    """
    if not isinstance(segment, str) or not SEGMENT_PATTERN.fullmatch(segment):
        raise ValueError(f"invalid Redis key {what}: expected 1-128 chars of [A-Za-z0-9_.-]")
    return segment


def digest_segment(value: str) -> str:
    """Return a 128-bit SHA-256 hex digest of ``value``, usable as a key segment."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]


class KeyBuilder:
    """Builds key names under ``<prefix>:<app>:<env>``.

    Use a distinct ``app``/``env`` (or Redis logical database) per deployment so shared
    Redis instances cannot collide. With ``cluster_hash_tag=True`` the root becomes
    ``<prefix>:{<app>:<env>}`` so every key of the deployment hashes to one Redis Cluster
    slot, which multi-key Lua scripts require (at the cost of not sharding that app).
    """

    def __init__(self, app: str, env: str, *, prefix: str = "papita", cluster_hash_tag: bool = False) -> None:
        validate_segment(prefix, what="prefix")
        validate_segment(app, what="app")
        validate_segment(env, what="env")
        self.app = app
        self.env = env
        self.root = f"{prefix}:{{{app}:{env}}}" if cluster_hash_tag else f"{prefix}:{app}:{env}"

    def build(self, *segments: str) -> str:
        """Join validated ``segments`` under the root."""
        if not segments:
            raise ValueError("at least one key segment is required")
        for segment in segments:
            validate_segment(segment)
        return ":".join((self.root, *segments))

    def tenant(self, tenant_id: str, *parts: str) -> str:
        """Key scoped to one tenant: ``<root>:tenant:<tenant_id>:<parts>...``."""
        validate_segment(tenant_id, what="tenant_id")
        return self.build("tenant", tenant_id, *parts)

    def __repr__(self) -> str:
        return f"KeyBuilder(root={self.root!r})"
