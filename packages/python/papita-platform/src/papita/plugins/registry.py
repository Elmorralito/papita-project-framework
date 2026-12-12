"""Entry-point plugin registry with manifests, allowlisting and priority selection.

Plugins are discovered from ``importlib.metadata`` entry points. Each entry point
resolves to a zero-argument factory (usually a class) that carries a
``PLUGIN_MANIFEST`` attribute. Example ``pyproject.toml`` of a plugin distribution::

    [project.entry-points."acme.ingest"]
    csv-file = "acme_csv.plugin:CsvFileSource"

Security properties:

* When an allowlist is configured, entry points whose name is not on it are refused
  **before** they are imported, so their module code never runs.
* Entry point names that are not valid (lowercase) manifest names are refused before
  import, so a case variant of an allowlisted name never runs code.
* The manifest name must equal the entry point name, and an entry point name that
  appears more than once in a group (compared case-insensitively) is refused entirely
  (no name squatting).
* Load failures are logged and recorded with the exception *type* only; they never
  crash discovery and never leak exception messages into logs.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from importlib import metadata
from typing import Any, cast

from pydantic import ValidationError

from papita.plugins.errors import PluginLoadError, PluginNotFoundError, PluginRefusedError
from papita.plugins.manifest import CURRENT_API_VERSION, PluginManifest, is_valid_plugin_name

logger = logging.getLogger(__name__)

MANIFEST_ATTRIBUTE = "PLUGIN_MANIFEST"


class FailureStage(StrEnum):
    """Where a plugin failed."""

    LOAD = "load"
    MANIFEST = "manifest"
    DUPLICATE = "duplicate"
    INCOMPATIBLE = "incompatible"
    INSTANTIATE = "instantiate"
    TYPE = "type"


@dataclass(frozen=True, slots=True)
class PluginFailure:
    """A recorded plugin failure; carries no exception message by design."""

    name: str
    group: str
    stage: FailureStage
    error_type: str


@dataclass(slots=True)
class _Entry[T]:
    manifest: PluginManifest
    factory: Callable[[], T]
    explicit: bool
    instance: T | None = None
    loaded: bool = False
    broken: bool = False


def parse_allowlist(raw: str | None) -> frozenset[str] | None:
    """Parse a comma-separated allowlist.

    ``None`` (variable unset) means "no allowlist configured"; a set-but-empty value
    yields an empty allowlist, which refuses every plugin (fail closed).
    """
    if raw is None:
        return None
    return frozenset(part.strip().lower() for part in raw.split(",") if part.strip())


def _sort_key(manifest: PluginManifest) -> tuple[int, str]:
    return (-manifest.priority, manifest.name)


class PluginRegistry[T]:
    """Thread-safe, lazily discovered registry of plugins of one entry-point group.

    Args:
        group: Entry-point group to discover, e.g. ``"acme.ingest"``.
        allowlist_env: Name of an environment variable holding a comma-separated
            allowlist of plugin names. Unset means no restriction from the
            environment; set-but-empty refuses everything.
        allowlist: Explicit allowlist. When both sources are configured, only names
            present in **both** are accepted.
        expected_type: Optional class (or ``runtime_checkable`` protocol) every
            plugin instance must be an instance of.
        supported_api_versions: Manifest ``api_version`` values this registry accepts.
        discover_entry_points: Set ``False`` to use explicit :meth:`register` only.
    """

    def __init__(
        self,
        group: str,
        *,
        allowlist_env: str | None = None,
        allowlist: Iterable[str] | None = None,
        expected_type: type[Any] | None = None,
        supported_api_versions: Collection[int] = (CURRENT_API_VERSION,),
        discover_entry_points: bool = True,
    ) -> None:
        if not group.strip():
            raise ValueError("group must not be empty")
        self._group = group.strip()
        self._allowlist_env = allowlist_env
        self._explicit_allowlist = (
            frozenset(name.strip().lower() for name in allowlist if name.strip())
            if allowlist is not None
            else None
        )
        self._expected_type = expected_type
        self._api_versions = frozenset(supported_api_versions)
        self._discover = discover_entry_points
        self._lock = threading.RLock()
        self._entries: dict[str, _Entry[T]] = {}
        self._failures: list[PluginFailure] = []
        self._refused: set[str] = set()
        self._discovered = False

    @property
    def group(self) -> str:
        """Entry-point group this registry discovers."""
        return self._group

    def effective_allowlist(self) -> frozenset[str] | None:
        """Allowlist currently in force, or ``None`` when every plugin is allowed."""
        env = parse_allowlist(os.environ.get(self._allowlist_env)) if self._allowlist_env else None
        if env is None:
            return self._explicit_allowlist
        if self._explicit_allowlist is None:
            return env
        return env & self._explicit_allowlist

    def _is_allowed(self, name: str, allowlist: frozenset[str] | None) -> bool:
        return allowlist is None or name.lower() in allowlist

    def _record(self, name: str, stage: FailureStage, error_type: str) -> None:
        self._failures.append(PluginFailure(name, self._group, stage, error_type))
        logger.warning("plugin %r in group %r failed at %s (%s)", name, self._group, stage.value, error_type)

    # -- registration -------------------------------------------------------------

    def register(
        self,
        manifest: PluginManifest,
        factory: Callable[[], T],
        *,
        replace: bool = False,
    ) -> None:
        """Register a plugin explicitly (tests, built-ins, dependency injection).

        Explicit registrations obey the same allowlist and API-version rules as
        entry points and take precedence over an entry point with the same name.

        Raises:
            PluginRefusedError: Not allowlisted, incompatible, or a duplicate name
                without ``replace=True``.
        """
        if not isinstance(manifest, PluginManifest):
            raise TypeError("manifest must be a PluginManifest")
        if not callable(factory):
            raise TypeError("factory must be callable")
        with self._lock:
            if not self._is_allowed(manifest.name, self.effective_allowlist()):
                raise PluginRefusedError(f"plugin {manifest.name!r} is not allowlisted")
            if manifest.api_version not in self._api_versions:
                raise PluginRefusedError(
                    f"plugin {manifest.name!r} targets unsupported api_version {manifest.api_version}"
                )
            existing = self._entries.get(manifest.name)
            if existing is not None and existing.explicit and not replace:
                raise PluginRefusedError(f"plugin {manifest.name!r} is already registered")
            self._entries[manifest.name] = _Entry(manifest=manifest, factory=factory, explicit=True)

    # -- discovery ----------------------------------------------------------------

    def _ensure_discovered(self) -> None:
        with self._lock:
            if self._discovered:
                return
            self._discovered = True
            if self._discover:
                self._discover_entry_points()

    def _discover_entry_points(self) -> None:
        allowlist = self.effective_allowlist()
        try:
            found = list(metadata.entry_points(group=self._group))
        except Exception as exc:  # noqa: BLE001 - metadata backends are third-party code
            self._record("*", FailureStage.LOAD, type(exc).__name__)
            return
        counts: dict[str, int] = {}
        for ep in found:
            folded = ep.name.lower()
            counts[folded] = counts.get(folded, 0) + 1
        for ep in found:
            name = ep.name
            if not self._is_allowed(name, allowlist):
                if name not in self._refused:
                    self._refused.add(name)
                    logger.info("plugin %r in group %r refused: not allowlisted", name, self._group)
                continue
            if not is_valid_plugin_name(name):
                if not any(f.name == name and f.stage is FailureStage.MANIFEST for f in self._failures):
                    self._record(name, FailureStage.MANIFEST, "InvalidEntryPointName")
                continue
            if counts[name] > 1:
                if not any(f.name == name and f.stage is FailureStage.DUPLICATE for f in self._failures):
                    self._record(name, FailureStage.DUPLICATE, "DuplicateEntryPoint")
                continue
            existing = self._entries.get(name)
            if existing is not None and existing.explicit:
                self._record(name, FailureStage.DUPLICATE, "ShadowedByExplicitRegistration")
                continue
            self._load_entry_point(ep)

    def _load_entry_point(self, ep: metadata.EntryPoint) -> None:
        name = ep.name
        try:
            loaded = ep.load()
        except Exception as exc:  # noqa: BLE001 - plugin import code is untrusted
            self._record(name, FailureStage.LOAD, type(exc).__name__)
            return
        if not callable(loaded):
            self._record(name, FailureStage.LOAD, "NotCallable")
            return
        raw_manifest = getattr(loaded, MANIFEST_ATTRIBUTE, None)
        try:
            if isinstance(raw_manifest, PluginManifest):
                manifest = raw_manifest
            elif isinstance(raw_manifest, Mapping):
                manifest = PluginManifest.model_validate(dict(raw_manifest))
            else:
                self._record(name, FailureStage.MANIFEST, "MissingManifest")
                return
        except ValidationError:
            self._record(name, FailureStage.MANIFEST, "ValidationError")
            return
        if manifest.name != name:
            self._record(name, FailureStage.MANIFEST, "NameMismatch")
            return
        if manifest.api_version not in self._api_versions:
            self._record(name, FailureStage.INCOMPATIBLE, f"ApiVersion{manifest.api_version}")
            return
        self._entries[name] = _Entry(manifest=manifest, factory=cast(Callable[[], T], loaded), explicit=False)

    def reload(self) -> None:
        """Forget discovered plugins, cached instances and failures; rediscover lazily.

        Explicit registrations are kept (their cached instances are dropped).
        """
        with self._lock:
            self._entries = {
                name: _Entry(manifest=e.manifest, factory=e.factory, explicit=True)
                for name, e in self._entries.items()
                if e.explicit
            }
            self._failures.clear()
            self._refused.clear()
            self._discovered = False

    # -- lookup -------------------------------------------------------------------

    def _instantiate(self, entry: _Entry[T]) -> T:
        with self._lock:
            name = entry.manifest.name
            if entry.loaded:
                return cast(T, entry.instance)
            if entry.broken:
                raise PluginLoadError(name, "PreviouslyFailed")
            try:
                instance = entry.factory()
            except Exception as exc:  # plugin constructors are untrusted
                entry.broken = True
                self._record(name, FailureStage.INSTANTIATE, type(exc).__name__)
                raise PluginLoadError(name, type(exc).__name__) from exc
            if self._expected_type is not None and not isinstance(instance, self._expected_type):
                entry.broken = True
                self._record(name, FailureStage.TYPE, type(instance).__name__)
                raise PluginLoadError(name, "TypeMismatch")
            entry.instance = instance
            entry.loaded = True
            return instance

    def get(self, name: str) -> T:
        """Return the (cached) instance of plugin ``name``.

        Raises:
            PluginNotFoundError: Unknown, refused or failed-to-discover name.
            PluginLoadError: The factory raised or returned the wrong type.
        """
        self._ensure_discovered()
        with self._lock:
            entry = self._entries.get(name.strip().lower())
        if entry is None:
            raise PluginNotFoundError(f"no plugin named {name!r} in group {self._group!r}")
        return self._instantiate(entry)

    def _sorted_entries(self, kind: str | None) -> list[_Entry[T]]:
        self._ensure_discovered()
        with self._lock:
            entries = [e for e in self._entries.values() if kind is None or e.manifest.kind == kind]
        return sorted(entries, key=lambda e: _sort_key(e.manifest))

    def select(self, kind: str) -> T:
        """Return the highest-priority usable plugin of ``kind`` (ties broken by name).

        Plugins that fail to initialise are skipped (and recorded in :meth:`failures`).
        """
        for entry in self._sorted_entries(kind):
            try:
                return self._instantiate(entry)
            except PluginLoadError:
                continue
        raise PluginNotFoundError(f"no usable plugin of kind {kind!r} in group {self._group!r}")

    def all(self, kind: str | None = None) -> list[T]:
        """Instantiate every usable plugin (optionally of one kind), highest priority first."""
        instances: list[T] = []
        for entry in self._sorted_entries(kind):
            try:
                instances.append(self._instantiate(entry))
            except PluginLoadError:
                continue
        return instances

    def manifests(self, kind: str | None = None) -> list[PluginManifest]:
        """Manifests of registered plugins, highest priority first, without instantiating."""
        return [e.manifest for e in self._sorted_entries(kind)]

    def names(self) -> list[str]:
        """Sorted names of registered (accepted) plugins."""
        self._ensure_discovered()
        with self._lock:
            return sorted(self._entries)

    def failures(self) -> tuple[PluginFailure, ...]:
        """Failures recorded since construction or the last :meth:`reload`."""
        self._ensure_discovered()
        with self._lock:
            return tuple(self._failures)

    def refused(self) -> tuple[str, ...]:
        """Entry-point names skipped because they were not allowlisted."""
        self._ensure_discovered()
        with self._lock:
            return tuple(sorted(self._refused))
