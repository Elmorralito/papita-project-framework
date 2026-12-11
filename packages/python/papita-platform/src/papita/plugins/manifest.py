"""Plugin manifest: the non-secret metadata every plugin declares."""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field, field_validator

CURRENT_API_VERSION = 1
"""Plugin API version understood by this release of the framework."""

_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
_KIND = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_CAPABILITY = re.compile(r"^[a-z][a-z0-9_.:-]{0,63}$")
_VERSION = re.compile(r"^\d{1,6}\.\d{1,6}\.\d{1,6}(?:-[0-9A-Za-z.-]{1,64})?(?:\+[0-9A-Za-z.-]{1,64})?$")


def is_valid_plugin_name(name: str) -> bool:
    """Return True when ``name`` is a valid (lowercase) :class:`PluginManifest` name.

    Args:
        name: Candidate plugin or entry point name.

    Returns:
        Whether ``name`` matches ``[a-z0-9][a-z0-9._-]{0,127}`` exactly.
    """
    return _NAME.fullmatch(name) is not None


class PluginManifest(BaseModel):
    """Validated metadata describing one plugin.

    Plugins expose it as a ``PLUGIN_MANIFEST`` attribute on the object their entry
    point resolves to (a class or factory), either as an instance of this model or as
    a mapping that validates against it.

    Attributes:
        name: Unique plugin name inside its entry-point group; must equal the entry
            point name so one distribution cannot impersonate another.
        version: Semantic version of the plugin (``MAJOR.MINOR.PATCH[-pre][+build]``).
        kind: Free-form role label used by :meth:`PluginRegistry.select`
            (for example ``"source"``, ``"parser"`` or ``"sink"``).
        priority: Higher wins when several plugins share a kind.
        capabilities: Optional feature flags the plugin advertises.
        api_version: Plugin API version the plugin was written against.
        description: Short human-readable summary.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=128)
    version: str = Field(default="1.0.0", max_length=96)
    kind: str = Field(min_length=1, max_length=64)
    priority: int = Field(default=0, ge=-1000, le=1000)
    capabilities: frozenset[str] = frozenset()
    api_version: int = Field(default=CURRENT_API_VERSION, ge=1, le=1000)
    description: str = Field(default="", max_length=500)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not _NAME.fullmatch(value):
            raise ValueError("name must be lowercase [a-z0-9._-] and start with a letter or digit")
        return value

    @field_validator("kind")
    @classmethod
    def _kind(cls, value: str) -> str:
        if not _KIND.fullmatch(value):
            raise ValueError("kind must be lowercase [a-z0-9_-] and start with a letter")
        return value

    @field_validator("version")
    @classmethod
    def _version(cls, value: str) -> str:
        if not _VERSION.fullmatch(value):
            raise ValueError("version must be MAJOR.MINOR.PATCH with optional pre-release/build")
        return value

    @field_validator("capabilities")
    @classmethod
    def _capabilities(cls, value: frozenset[str]) -> frozenset[str]:
        if len(value) > 64:
            raise ValueError("at most 64 capabilities are allowed")
        for capability in value:
            if not _CAPABILITY.fullmatch(capability):
                raise ValueError(f"invalid capability {capability!r}")
        return value
