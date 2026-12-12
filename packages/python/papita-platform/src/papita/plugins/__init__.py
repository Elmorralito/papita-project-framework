"""Plugin discovery and ingestion ports (no optional extra required).

* :class:`PluginRegistry` discovers entry-point plugins, validates their
  :class:`PluginManifest`, applies an allowlist and selects by priority.
* :class:`IngestionRunner` drives ``Source -> Parser -> validator -> Sink -> Acknowledger``
  per item, dead-lettering redacted payloads of items that can never succeed.
"""

from papita.plugins.deadletter import (
    DeadLetter,
    DeadLetterSink,
    ErrorStage,
    InMemoryDeadLetterSink,
    luhn_valid,
    redact_payload,
    redact_text,
)
from papita.plugins.errors import (
    PluginError,
    PluginLoadError,
    PluginNotFoundError,
    PluginRefusedError,
)
from papita.plugins.ingestion import (
    Acknowledger,
    IngestionRunner,
    ItemError,
    MissingItemRefError,
    Parser,
    RawItem,
    RunResult,
    Sink,
    Source,
    Validator,
)
from papita.plugins.manifest import CURRENT_API_VERSION, PluginManifest
from papita.plugins.registry import (
    MANIFEST_ATTRIBUTE,
    FailureStage,
    PluginFailure,
    PluginRegistry,
    parse_allowlist,
)

__all__ = [
    "CURRENT_API_VERSION",
    "MANIFEST_ATTRIBUTE",
    "Acknowledger",
    "DeadLetter",
    "DeadLetterSink",
    "ErrorStage",
    "FailureStage",
    "InMemoryDeadLetterSink",
    "IngestionRunner",
    "ItemError",
    "MissingItemRefError",
    "Parser",
    "PluginError",
    "PluginFailure",
    "PluginLoadError",
    "PluginManifest",
    "PluginNotFoundError",
    "PluginRefusedError",
    "PluginRegistry",
    "RawItem",
    "RunResult",
    "Sink",
    "Source",
    "Validator",
    "luhn_valid",
    "parse_allowlist",
    "redact_payload",
    "redact_text",
]
