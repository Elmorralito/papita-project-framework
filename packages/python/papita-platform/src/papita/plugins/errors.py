"""Errors raised by the plugin registry."""

from __future__ import annotations


class PluginError(RuntimeError):
    """Base class for plugin registry errors."""


class PluginNotFoundError(PluginError, LookupError):
    """No usable plugin matches the requested name or kind."""


class PluginRefusedError(PluginError):
    """A plugin was refused (not allowlisted, duplicate, or incompatible)."""


class PluginLoadError(PluginError):
    """A plugin factory failed to load or initialise.

    Only the plugin name and the exception *type* are carried in the message; the
    original exception is chained for debugging but never logged by the registry.
    """

    def __init__(self, name: str, error_type: str) -> None:
        self.name = name
        self.error_type = error_type
        super().__init__(f"plugin {name!r} failed to initialise ({error_type})")
