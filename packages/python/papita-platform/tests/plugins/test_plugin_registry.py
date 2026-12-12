from __future__ import annotations

import logging
import sys
import threading
import time
import types
from dataclasses import dataclass
from importlib import metadata
from typing import Any, ClassVar

import pytest
from pydantic import ValidationError

from papita.plugins import (
    CURRENT_API_VERSION,
    FailureStage,
    PluginLoadError,
    PluginManifest,
    PluginNotFoundError,
    PluginRefusedError,
    PluginRegistry,
    parse_allowlist,
)
from papita.plugins import registry as registry_module

GROUP = "acme.ingest"


@dataclass
class FakeEntryPoint:
    name: str
    target: Any = None
    error: BaseException | None = None
    loads: int = 0

    def load(self) -> Any:
        self.loads += 1
        if self.error is not None:
            raise self.error
        return self.target


def make_plugin(name: str, kind: str = "source", priority: int = 0, **manifest: Any) -> type:
    """Build a plugin class carrying a manifest."""

    class Plugin:
        PLUGIN_MANIFEST = PluginManifest(name=name, kind=kind, priority=priority, **manifest)
        created = 0

        def __init__(self) -> None:
            type(self).created += 1

    Plugin.__name__ = f"Plugin_{name.replace('-', '_')}"
    return Plugin


@pytest.fixture
def entry_points(monkeypatch: pytest.MonkeyPatch) -> list[FakeEntryPoint]:
    found: list[FakeEntryPoint] = []

    def fake(*, group: str) -> list[FakeEntryPoint]:
        return list(found) if group == GROUP else []

    monkeypatch.setattr(registry_module.metadata, "entry_points", fake)
    return found


class TestManifest:
    def test_defaults(self) -> None:
        manifest = PluginManifest(name="csv-file", kind="source")
        assert manifest.version == "1.0.0"
        assert manifest.priority == 0
        assert manifest.api_version == CURRENT_API_VERSION
        assert manifest.capabilities == frozenset()

    @pytest.mark.parametrize(
        "fields",
        [
            {"name": "Bad Name", "kind": "source"},
            {"name": "-leading", "kind": "source"},
            {"name": "csv", "kind": "1source"},
            {"name": "csv", "kind": "source", "version": "1.0"},
            {"name": "csv", "kind": "source", "priority": 5000},
            {"name": "csv", "kind": "source", "capabilities": {"Bad Cap"}},
            {"name": "csv", "kind": "source", "capabilities": {f"cap{i}" for i in range(65)}},
            {"name": "csv", "kind": "source", "unexpected": True},
        ],
    )
    def test_invalid(self, fields: dict[str, Any]) -> None:
        with pytest.raises(ValidationError):
            PluginManifest(**fields)

    def test_frozen_and_valid_extras(self) -> None:
        manifest = PluginManifest(
            name="json.parser",
            kind="parser",
            version="2.1.0-rc.1+build.5",
            capabilities={"stream", "schema:v2"},
        )
        with pytest.raises(ValidationError):
            manifest.priority = 3  # type: ignore[misc]


class TestParseAllowlist:
    def test_unset_means_none(self) -> None:
        assert parse_allowlist(None) is None

    def test_empty_is_fail_closed(self) -> None:
        assert parse_allowlist("") == frozenset()

    def test_normalises(self) -> None:
        assert parse_allowlist(" CSV-File , ,json ") == frozenset({"csv-file", "json"})


class TestDiscovery:
    def test_loads_and_caches(self, entry_points: list[FakeEntryPoint]) -> None:
        plugin = make_plugin("csv-file")
        entry_points.append(FakeEntryPoint("csv-file", plugin))
        registry: PluginRegistry[Any] = PluginRegistry(GROUP)
        first = registry.get("csv-file")
        assert registry.get(" CSV-FILE ") is first
        assert plugin.created == 1
        assert registry.names() == ["csv-file"]
        assert registry.group == GROUP
        assert registry.failures() == ()

    def test_discovery_is_lazy(self, entry_points: list[FakeEntryPoint]) -> None:
        ep = FakeEntryPoint("csv-file", make_plugin("csv-file"))
        entry_points.append(ep)
        registry: PluginRegistry[Any] = PluginRegistry(GROUP)
        assert ep.loads == 0
        registry.names()
        registry.names()
        assert ep.loads == 1

    def test_allowlist_refuses_before_import(self, entry_points: list[FakeEntryPoint]) -> None:
        allowed = FakeEntryPoint("csv-file", make_plugin("csv-file"))
        blocked = FakeEntryPoint("webhook", make_plugin("webhook", kind="sink"))
        entry_points.extend([allowed, blocked])
        registry: PluginRegistry[Any] = PluginRegistry(GROUP, allowlist=["CSV-FILE"])
        assert registry.names() == ["csv-file"]
        assert blocked.loads == 0
        assert registry.refused() == ("webhook",)
        with pytest.raises(PluginNotFoundError):
            registry.get("webhook")

    def test_env_allowlist_empty_refuses_everything(
        self, entry_points: list[FakeEntryPoint], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ep = FakeEntryPoint("csv-file", make_plugin("csv-file"))
        entry_points.append(ep)
        monkeypatch.setenv("ACME_PLUGINS", "")
        registry: PluginRegistry[Any] = PluginRegistry(GROUP, allowlist_env="ACME_PLUGINS")
        assert registry.names() == []
        assert ep.loads == 0
        assert registry.effective_allowlist() == frozenset()

    def test_env_and_explicit_allowlists_intersect(
        self, entry_points: list[FakeEntryPoint], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        entry_points.extend(
            FakeEntryPoint(name, make_plugin(name)) for name in ("csv-file", "json-lines", "webhook")
        )
        monkeypatch.setenv("ACME_PLUGINS", "csv-file,json-lines")
        registry: PluginRegistry[Any] = PluginRegistry(
            GROUP, allowlist_env="ACME_PLUGINS", allowlist=["json-lines", "webhook"]
        )
        assert registry.effective_allowlist() == frozenset({"json-lines"})
        assert registry.names() == ["json-lines"]

    def test_env_allowlist_unset_uses_explicit(self, entry_points: list[FakeEntryPoint]) -> None:
        registry: PluginRegistry[Any] = PluginRegistry(GROUP, allowlist_env="ACME_UNSET_VAR")
        assert registry.effective_allowlist() is None
        only_env = PluginRegistry[Any](GROUP, allowlist_env="ACME_UNSET_VAR", allowlist=["x"])
        assert only_env.effective_allowlist() == frozenset({"x"})

    def test_env_allowlist_alone(
        self, entry_points: list[FakeEntryPoint], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ACME_PLUGINS", "csv-file")
        registry: PluginRegistry[Any] = PluginRegistry(GROUP, allowlist_env="ACME_PLUGINS")
        assert registry.effective_allowlist() == frozenset({"csv-file"})

    def test_manifest_mapping_is_validated(self, entry_points: list[FakeEntryPoint]) -> None:
        class Plugin:
            PLUGIN_MANIFEST: ClassVar[dict[str, Any]] = {
                "name": "json-lines",
                "kind": "parser",
                "priority": 3,
            }

        entry_points.append(FakeEntryPoint("json-lines", Plugin))
        registry: PluginRegistry[Any] = PluginRegistry(GROUP)
        assert registry.manifests()[0].priority == 3

    @pytest.mark.parametrize(
        ("target", "stage", "error_type"),
        [
            (type("NoManifest", (), {}), FailureStage.MANIFEST, "MissingManifest"),
            (
                type("BadManifest", (), {"PLUGIN_MANIFEST": {"name": "broken", "kind": "Bad Kind"}}),
                FailureStage.MANIFEST,
                "ValidationError",
            ),
            (make_plugin("other-name"), FailureStage.MANIFEST, "NameMismatch"),
            (make_plugin("broken", api_version=99), FailureStage.INCOMPATIBLE, "ApiVersion99"),
            (42, FailureStage.LOAD, "NotCallable"),
        ],
    )
    def test_invalid_plugins_are_recorded(
        self,
        entry_points: list[FakeEntryPoint],
        target: Any,
        stage: FailureStage,
        error_type: str,
    ) -> None:
        entry_points.append(FakeEntryPoint("broken", target))
        registry: PluginRegistry[Any] = PluginRegistry(GROUP)
        assert registry.names() == []
        (failure,) = registry.failures()
        assert (failure.name, failure.group, failure.stage, failure.error_type) == (
            "broken",
            GROUP,
            stage,
            error_type,
        )

    def test_import_failure_does_not_leak_message(
        self, entry_points: list[FakeEntryPoint], caplog: pytest.LogCaptureFixture
    ) -> None:
        detail = "internal-detail-must-not-leak"
        entry_points.append(FakeEntryPoint("broken", error=RuntimeError(detail)))
        entry_points.append(FakeEntryPoint("csv-file", make_plugin("csv-file")))
        caplog.set_level(logging.DEBUG)
        registry: PluginRegistry[Any] = PluginRegistry(GROUP)
        assert registry.names() == ["csv-file"]
        (failure,) = registry.failures()
        assert failure.error_type == "RuntimeError"
        assert detail not in repr(failure)
        assert detail not in caplog.text

    def test_duplicate_entry_point_names_are_refused(self, entry_points: list[FakeEntryPoint]) -> None:
        first = FakeEntryPoint("csv-file", make_plugin("csv-file"))
        second = FakeEntryPoint("csv-file", make_plugin("csv-file", priority=100))
        entry_points.extend([first, second])
        registry: PluginRegistry[Any] = PluginRegistry(GROUP)
        assert registry.names() == []
        assert first.loads == second.loads == 0
        stages = [(f.stage, f.error_type) for f in registry.failures()]
        assert stages == [(FailureStage.DUPLICATE, "DuplicateEntryPoint")]

    def test_case_variant_names_are_refused_before_import(self, entry_points: list[FakeEntryPoint]) -> None:
        variant = FakeEntryPoint("CSV-File", make_plugin("csv-file"))
        entry_points.append(variant)
        registry: PluginRegistry[Any] = PluginRegistry(GROUP, allowlist=["csv-file"])
        assert registry.names() == []
        assert variant.loads == 0
        stages = [(f.name, f.stage, f.error_type) for f in registry.failures()]
        assert stages == [("CSV-File", FailureStage.MANIFEST, "InvalidEntryPointName")]

    def test_case_variant_duplicates_refuse_the_canonical_name(
        self, entry_points: list[FakeEntryPoint]
    ) -> None:
        canonical = FakeEntryPoint("csv-file", make_plugin("csv-file"))
        variant = FakeEntryPoint("Csv-File", make_plugin("csv-file", priority=100))
        entry_points.extend([canonical, variant, FakeEntryPoint("Csv-File", make_plugin("csv-file"))])
        registry: PluginRegistry[Any] = PluginRegistry(GROUP)
        assert registry.names() == []
        assert canonical.loads == variant.loads == 0
        stages = sorted((f.name, f.error_type) for f in registry.failures())
        assert stages == [("Csv-File", "InvalidEntryPointName"), ("csv-file", "DuplicateEntryPoint")]

    def test_metadata_backend_failure(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def broken(*, group: str) -> list[Any]:
            raise OSError("metadata unreadable")

        monkeypatch.setattr(registry_module.metadata, "entry_points", broken)
        registry: PluginRegistry[Any] = PluginRegistry(GROUP)
        assert registry.names() == []
        assert registry.failures()[0].name == "*"

    def test_real_entry_point_object(self, monkeypatch: pytest.MonkeyPatch) -> None:
        module = types.ModuleType("acme_csv_plugin")
        module.CsvFileSource = make_plugin("csv-file")  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "acme_csv_plugin", module)
        ep = metadata.EntryPoint(name="csv-file", value="acme_csv_plugin:CsvFileSource", group=GROUP)
        monkeypatch.setattr(
            registry_module.metadata, "entry_points", lambda *, group: [ep] if group == GROUP else []
        )
        registry: PluginRegistry[Any] = PluginRegistry(GROUP)
        assert type(registry.get("csv-file")).__name__ == "Plugin_csv_file"

    def test_discovery_can_be_disabled(self, entry_points: list[FakeEntryPoint]) -> None:
        ep = FakeEntryPoint("csv-file", make_plugin("csv-file"))
        entry_points.append(ep)
        registry: PluginRegistry[Any] = PluginRegistry(GROUP, discover_entry_points=False)
        assert registry.names() == []
        assert ep.loads == 0

    def test_blank_group_rejected(self) -> None:
        with pytest.raises(ValueError, match="group"):
            PluginRegistry("  ")


class TestRegister:
    def test_register_and_get(self) -> None:
        registry: PluginRegistry[object] = PluginRegistry(GROUP, discover_entry_points=False)
        sentinel = object()
        registry.register(PluginManifest(name="webhook", kind="sink"), lambda: sentinel)
        assert registry.get("webhook") is sentinel

    def test_register_obeys_allowlist(self) -> None:
        registry: PluginRegistry[object] = PluginRegistry(GROUP, allowlist=["csv-file"])
        with pytest.raises(PluginRefusedError, match="not allowlisted"):
            registry.register(PluginManifest(name="webhook", kind="sink"), object)

    def test_register_obeys_api_version(self) -> None:
        registry: PluginRegistry[object] = PluginRegistry(GROUP)
        with pytest.raises(PluginRefusedError, match="api_version"):
            registry.register(PluginManifest(name="webhook", kind="sink", api_version=7), object)

    def test_duplicate_and_replace(self) -> None:
        registry: PluginRegistry[str] = PluginRegistry(GROUP, discover_entry_points=False)
        manifest = PluginManifest(name="webhook", kind="sink")
        registry.register(manifest, lambda: "first")
        with pytest.raises(PluginRefusedError, match="already registered"):
            registry.register(manifest, lambda: "second")
        registry.register(manifest, lambda: "second", replace=True)
        assert registry.get("webhook") == "second"

    def test_type_checks(self) -> None:
        registry: PluginRegistry[object] = PluginRegistry(GROUP)
        with pytest.raises(TypeError, match="manifest"):
            registry.register({"name": "x", "kind": "sink"}, object)  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="callable"):
            registry.register(PluginManifest(name="x", kind="sink"), 3)  # type: ignore[arg-type]

    def test_explicit_shadows_entry_point(self, entry_points: list[FakeEntryPoint]) -> None:
        ep = FakeEntryPoint("csv-file", make_plugin("csv-file"))
        entry_points.append(ep)
        registry: PluginRegistry[object] = PluginRegistry(GROUP)
        registry.register(PluginManifest(name="csv-file", kind="source"), lambda: "explicit")
        assert registry.get("csv-file") == "explicit"
        assert ep.loads == 0
        assert registry.failures()[0].error_type == "ShadowedByExplicitRegistration"

    def test_reload_keeps_explicit_and_rediscovers(self, entry_points: list[FakeEntryPoint]) -> None:
        entry_points.append(FakeEntryPoint("csv-file", make_plugin("csv-file")))
        registry: PluginRegistry[Any] = PluginRegistry(GROUP)
        registry.register(PluginManifest(name="webhook", kind="sink"), object)
        first = registry.get("webhook")
        assert registry.names() == ["csv-file", "webhook"]
        entry_points.clear()
        registry.reload()
        assert registry.names() == ["webhook"]
        assert registry.get("webhook") is not first


class TestSelection:
    @pytest.fixture
    def registry(self) -> PluginRegistry[str]:
        registry: PluginRegistry[str] = PluginRegistry(GROUP, discover_entry_points=False)
        registry.register(PluginManifest(name="csv-b", kind="source", priority=5), lambda: "csv-b")
        registry.register(PluginManifest(name="csv-a", kind="source", priority=5), lambda: "csv-a")
        registry.register(PluginManifest(name="csv-low", kind="source", priority=-1), lambda: "csv-low")
        registry.register(PluginManifest(name="webhook", kind="sink", priority=50), lambda: "webhook")
        return registry

    def test_select_highest_priority_then_name(self, registry: PluginRegistry[str]) -> None:
        assert registry.select("source") == "csv-a"
        assert registry.select("sink") == "webhook"

    def test_all_and_manifests(self, registry: PluginRegistry[str]) -> None:
        assert registry.all("source") == ["csv-a", "csv-b", "csv-low"]
        assert registry.all() == ["webhook", "csv-a", "csv-b", "csv-low"]
        assert [m.name for m in registry.manifests("sink")] == ["webhook"]

    def test_select_skips_broken_plugins(self, registry: PluginRegistry[str]) -> None:
        def explode() -> str:
            raise RuntimeError("constructor detail")

        registry.register(PluginManifest(name="csv-top", kind="source", priority=99), explode)
        assert registry.select("source") == "csv-a"
        assert "csv-top" not in registry.all("source")
        failure = registry.failures()[0]
        assert (failure.stage, failure.error_type) == (FailureStage.INSTANTIATE, "RuntimeError")
        with pytest.raises(PluginLoadError, match="PreviouslyFailed"):
            registry.get("csv-top")

    def test_select_unknown_kind(self, registry: PluginRegistry[str]) -> None:
        with pytest.raises(PluginNotFoundError, match="parser"):
            registry.select("parser")

    def test_get_unknown(self, registry: PluginRegistry[str]) -> None:
        with pytest.raises(PluginNotFoundError):
            registry.get("missing")

    def test_instantiate_error_is_chained_not_logged(self, caplog: pytest.LogCaptureFixture) -> None:
        registry: PluginRegistry[object] = PluginRegistry(GROUP, discover_entry_points=False)
        detail = "secret-ish constructor detail"

        def explode() -> object:
            raise ValueError(detail)

        registry.register(PluginManifest(name="json", kind="parser"), explode)
        caplog.set_level(logging.DEBUG)
        with pytest.raises(PluginLoadError) as info:
            registry.get("json")
        assert info.value.error_type == "ValueError"
        assert detail not in str(info.value)
        assert detail not in caplog.text
        assert isinstance(info.value.__cause__, ValueError)


class TestExpectedType:
    def test_type_mismatch_is_refused(self) -> None:
        registry: PluginRegistry[int] = PluginRegistry(GROUP, expected_type=int, discover_entry_points=False)
        registry.register(PluginManifest(name="bad", kind="source"), lambda: "nope")  # type: ignore[arg-type,return-value]
        registry.register(PluginManifest(name="good", kind="source", priority=-5), lambda: 7)
        with pytest.raises(PluginLoadError, match="TypeMismatch"):
            registry.get("bad")
        assert registry.select("source") == 7
        assert registry.failures()[0].stage is FailureStage.TYPE


class TestThreadSafety:
    def test_concurrent_get_instantiates_once(self) -> None:
        calls: list[int] = []

        def slow_factory() -> object:
            calls.append(1)
            time.sleep(0.01)
            return object()

        registry: PluginRegistry[object] = PluginRegistry(GROUP, discover_entry_points=False)
        registry.register(PluginManifest(name="csv-file", kind="source"), slow_factory)
        results: list[object] = []
        barrier = threading.Barrier(16)

        def worker() -> None:
            barrier.wait()
            results.append(registry.get("csv-file"))

        threads = [threading.Thread(target=worker) for _ in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert len(calls) == 1
        assert len({id(r) for r in results}) == 1
