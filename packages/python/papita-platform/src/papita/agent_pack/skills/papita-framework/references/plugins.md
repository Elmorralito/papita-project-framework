# `papita.plugins`

Extra: none (ships with `papita-platform`). Entry-point plugin discovery with allowlists and
manifest checks, plus an ingestion runner that isolates failures per item and dead-letters
redacted payloads.

## Use it for

- Discovering pluggable sources, parsers or sinks from installed distributions, filtered by
  an allowlist and selected by kind and priority.
- Running `fetch -> parse -> validate -> persist -> acknowledge` over untrusted input without
  one bad item stopping the run.
- Keeping a dead-letter store that never becomes a second copy of sensitive input.

## Quick start

```python
from collections.abc import Iterator
from papita.plugins import IngestionRunner, PluginManifest, PluginRegistry, RawItem, Source

# Plugin distribution, pyproject.toml:
#   [project.entry-points."acme.ingest"]
#   csv-file = "acme_csv.plugin:CsvFileSource"


class CsvFileSource:
    PLUGIN_MANIFEST = PluginManifest(name="csv-file", kind="source", version="1.2.0", priority=10)
    name = "csv-file"

    def fetch(self) -> Iterator[RawItem]:
        for row_id, line in read_new_rows():
            yield RawItem(ref=row_id, payload=line, content_type="text/csv")

    def acknowledge(self, item: RawItem) -> None:
        mark_done(item.ref)


sources: PluginRegistry[Source] = PluginRegistry(
    "acme.ingest", allowlist_env="ACME_PLUGINS", expected_type=Source
)
runner = IngestionRunner(
    sources.select("source"),
    CsvRowParser(),
    ItemSink(uow_factory),
    dead_letters=dead_letter_repository,  # implements DeadLetterSink.write(letter)
    validator=validate_item,
)
result = runner.run()
if not result.ok:
    logger.warning("ingestion errors", extra={"by_stage": dict(result.errors_by_stage)})
```

## Key APIs

| Name | Purpose |
|---|---|
| `PluginRegistry(group, *, allowlist_env=None, allowlist=None, expected_type=None, supported_api_versions=(CURRENT_API_VERSION,), discover_entry_points=True)` | Thread-safe, lazily discovered registry for one entry-point group. When both allowlists are set, only names in both are accepted |
| `.get(name)`, `.select(kind)`, `.all(kind=None)`, `.manifests(kind=None)`, `.names()` | Cached instances; `select` returns the highest-priority usable plugin (ties by name) |
| `.failures()`, `.refused()`, `.effective_allowlist()`, `.reload()` | `PluginFailure(name, group, stage, error_type)` records (type only, never the message); refused names were never imported |
| `.register(manifest, factory, *, replace=False)` | Explicit registration for built-ins and tests; same allowlist and API-version rules |
| `PluginManifest(name, kind, version="1.0.0", priority=0, capabilities=frozenset(), api_version=CURRENT_API_VERSION, description="")` | Frozen metadata exposed as `PLUGIN_MANIFEST` (`MANIFEST_ATTRIBUTE`); `name` must equal the entry-point name |
| `parse_allowlist(raw)` | `None` = no allowlist; set-but-empty = refuse everything |
| `IngestionRunner(source, parser, sink, *, dead_letters, validator=None, acknowledger=None, max_items=None, max_recorded_errors=1000).run()` | Returns `RunResult` (`fetched`, `parsed`, `skipped`, `persisted`, `acknowledged`, `dead_lettered`, `failed`, `aborted`, `errors`, `errors_by_stage`, `ok`) |
| `Source.fetch()`, `Parser.parse(item)`, `Sink.persist(parsed, item)`, `Acknowledger.acknowledge(item)`, `Validator` | Ports; `RawItem(ref, payload, content_type=None, metadata={})` |
| `ErrorStage` (`FETCH`, `PARSE`, `VALIDATION`, `PERSIST`, `ACK`), `ItemError` | Per-item outcome; messages are redacted and bounded |
| `DeadLetter.build(...)`, `DeadLetterSink`, `InMemoryDeadLetterSink`, `redact_payload`, `redact_text` | Redacted dead letters (card numbers, tokens, control/bidi characters; long or binary payloads become a hash + length) |
| `PluginError`, `PluginNotFoundError`, `PluginRefusedError`, `PluginLoadError`, `MissingItemRefError` | Errors |

## Invariants

- Production registries MUST have an allowlist (`allowlist_env` and/or `allowlist`).
  Non-allowlisted entry points are refused before import; an empty value refuses all.
- A manifest `name` equals its entry-point name; duplicate names in a group are refused.
  Accept a new `api_version` only by adding it to `supported_api_versions`.
- `RawItem.ref` is stable and unique per source; sinks MUST be idempotent on it (persist
  failures are redelivered, and an ack can fail after a successful persist).
- PARSE and VALIDATION failures are dead-lettered and acknowledged only if the dead-letter
  write succeeded, so `DeadLetterSink.write` MUST raise on failure. PERSIST failures are
  never acknowledged.
- NEVER store or log raw payloads or plugin exception messages; build dead letters with
  `DeadLetter.build` and log exception types only.
- Manifests carry non-secret metadata only; treat plugin code as untrusted.

## Extension points

- New plugin: a distribution with an entry point in your group and a `PLUGIN_MANIFEST`
  (model instance or mapping). Use `capabilities` for feature flags.
- `expected_type=` with a `runtime_checkable` protocol (`Source`, `Acknowledger`) or a base
  class. A `name` attribute on the source labels logs and dead letters.
- Durable `DeadLetterSink` (table, queue, object store); explicit `acknowledger=` when the
  source cannot acknowledge; `validator=` for business rules; `max_items=` to bound a run.

## Verify

```bash
poetry run pytest -q tests/plugins tests/ingestion
# in the app's tests: assert registry.failures() == () and set(registry.refused()) <= expected
```

## Common mistakes

- Using a row index or timestamp as `ref`; redelivery then creates duplicates.
- Returning `None` from `parse` for broken input: that is a skip and gets acknowledged.
  Raise so the item is dead-lettered.
- Catching exceptions inside `Sink.persist`: the item is acknowledged without being stored.
- `InMemoryDeadLetterSink` outside tests; ignoring `registry.failures()` at startup.
