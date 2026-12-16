# `papita.jobs`

Extras: none for `PollingWorker` and `run_outbox_relay`; `papita-platform[sqlalchemy,postgres]`
for `build_outbox_relay`; `papita-platform[hatchet]` for `HatchetAdapter` (not included in
`[all]`). Background workers that stop cleanly, back off on failure and keep job input
tenant-scoped.

## Use it for

- Worker processes that call one function periodically (outbox relay, expiry scan,
  projector) with jitter, exponential backoff and a clean SIGTERM stop.
- Draining the transactional outbox from `papita.data`.
- Orchestrated tasks with validated per-tenant input, fair per-tenant concurrency and
  non-retryable invalid input.

## Quick start

```python
import signal
import threading
from sqlalchemy.orm import sessionmaker
from papita.data import TenancyConfig, TenantSessionFactory, build_engine
from papita.jobs import build_outbox_relay, run_outbox_relay

engine = build_engine(settings.database_url.get_secret_value())
tenants = TenantSessionFactory(sessionmaker(engine), TenancyConfig())
relay = build_outbox_relay(
    lambda: tenants.unscoped_session(reason="outbox relay"), outbox, publish_event, batch_size=50
)
stop = threading.Event()
signal.signal(signal.SIGTERM, lambda *_: stop.set())
run_outbox_relay(relay, interval=2.0, stop_event=stop, max_backoff=60.0)
```

Orchestrated, tenant-scoped task:

```python
from typing import Any
from papita.jobs import HatchetAdapter, HatchetSettings, InvalidJobInputError, TenantJobInput


class ExportInput(TenantJobInput):
    export_id: str


hatchet = HatchetAdapter(HatchetSettings())  # PAPITA_HATCHET_TOKEN from a secret store


def export_items(payload: ExportInput, ctx: Any) -> dict[str, str]:
    with tenants.tenant_session(payload.tenant_id) as session:
        export = session.get(Export, payload.export_id)
        if export is None:
            raise InvalidJobInputError("unknown export")  # fails once, message is generic
        run_export(session, export)
    return {"status": "done"}


task = hatchet.task(
    export_items,
    name="export-items",
    input_model=ExportInput,
    retries=3,
    concurrency=hatchet.tenant_concurrency(max_runs=2),
)
hatchet.worker("exports-worker", [task]).start()
```

## Key APIs

| Name | Purpose |
|---|---|
| `PollingWorker(task, *, interval=5.0, jitter=0.1, stop_event=None, max_backoff=300.0, sleep=None, logger=None, name="polling-worker", rng=...)` | Loop; after `n` consecutive failures waits `interval * 2**n` (capped), one success resets |
| `.run(*, max_iterations=None)`, `.run_once()`, `.stop()`, `.next_delay()`, `.consecutive_failures`, `.iterations`, `.stopped`, `.stop_event` | `stop()` interrupts the default sleep; failures are logged by exception type only |
| `run_outbox_relay(relay, *, interval=2.0, stop_event=None, jitter=0.1, max_backoff=60.0, max_batches_per_tick=10, sleep=None, logger=None, max_iterations=None)` | Calls `relay_once()` again while full batches (`relay.batch_size`) come back; returns events processed |
| `build_outbox_relay(session_factory, table, publisher, **options)`, `RelayLike` | Lazily builds `papita.data.outbox.OutboxRelay` (`batch_size=50`, `max_attempts=10`, `backoff`) |
| `HatchetSettings` (`PAPITA_HATCHET_`: `token`, `host_port`, `server_url`, `namespace=""`, `tls_strategy="tls"`, `allow_cluster_plaintext=False`, `tls_root_ca_file`, `tls_cert_file`, `tls_key_file`, `tls_server_name`, `worker_slots=4`) | JWT token required, no host defaults (unset addresses come from the token and are validated the same way), https only, plaintext only on loopback (or `*.svc`/`*.svc.cluster.local` when `tls_strategy="none"` and `allow_cluster_plaintext=True`), `mtls` needs all three files. `client_config_kwargs()` sets every address/TLS field explicitly, so the SDK's `HATCHET_CLIENT_*` variables and `.env` files cannot override them |
| `HatchetAdapter(settings=None, *, client=None, sdk=None)` | Lazy SDK client (targets `hatchet-sdk >=2,<3`); `.client`, `.sdk`, `.non_retryable(message)` |
| `.task(fn, *, name, input_model, retries=0, execution_timeout=timedelta(minutes=1), schedule_timeout=timedelta(minutes=5), concurrency=None, **options)` | Registers `fn(input, ctx)` with `deferred_input_validator(input_model)` and wraps it with `non_retryable_on_invalid_input(..., input_model=input_model)`, so input failing `input_model` is also non-retryable; `retries` in `0..20`. The model's JSON schema is not sent to Hatchet |
| `.tenant_concurrency(*, max_runs=1, strategy="GROUP_ROUND_ROBIN", field="tenant_id")`, `.worker(name, tasks, *, slots=None, labels=None)` | Fair per-tenant queueing (`ConcurrencyStrategy`); creates (does not start) a worker with optional `WorkerLabel` tags |
| `TenantJobInput`, `tenant_concurrency_key(tenant_id)`, `TENANT_ID_PATTERN` | Frozen, `extra="forbid"` input base; key is `"tenant:<id>"` |
| `non_retryable_on_invalid_input(fn, *, to_exception, input_model=None)`, `InvalidJobInputError` | `InvalidJobInputError` and `ValidationError` raised in the task (including validating the first argument with `input_model`) become a non-retryable error whose message carries only an error count or the public message, never input values |
| `deferred_input_validator(input_model)` | SDK `input_validator` that validates/serialises like `input_model` but passes invalid raw input through to the wrapper (the SDK would otherwise raise a retryable `ValidationError` that embeds values) |

## Invariants

- Job input that touches tenant data subclasses `TenantJobInput`; the task opens
  `tenant_session(payload.tenant_id)`. NEVER read tenant data through `unscoped_session` in
  a task; that is reserved for the relay and audited cross-tenant jobs.
- Register orchestrated tasks with `HatchetAdapter.task`; raise `InvalidJobInputError` for
  input that can never succeed. Use `tenant_concurrency()` so one tenant cannot starve others.
- Tasks and publishers are idempotent: delivery is at least once (retries, relay replays).
- Workers stop on SIGTERM via `stop()` or a shared `stop_event`; no bare `while True` loops.
- NEVER put secrets in job input (the orchestrator persists it) or log task exception
  messages. The Hatchet token comes from a secret store; `tls_strategy="none"` is limited
  to loopback or `*.svc` / `*.svc.cluster.local` with `allow_cluster_plaintext=True` (use a
  NetworkPolicy or mesh mTLS when opting in).

## Extension points

- Any zero-argument callable is a `PollTask`; any object with `relay_once() -> int` (and an
  optional `batch_size`) works with `run_outbox_relay`.
- `**options` pass through to the SDK task (e.g. `on_crons`, `backoff_factor`); custom
  `strategy` / `field` for concurrency.
- Tests inject `sleep`, `rng`, `stop_event`, `max_iterations`, and `client=` / `sdk=` doubles.

## Verify

```bash
poetry run pytest -q tests/jobs
# deterministic loops: PollingWorker(task, jitter=0.0, sleep=delays.append).run(max_iterations=3)
```

## Common mistakes

- Catching every exception inside the task and returning: no backoff, no retry, no signal.
- A custom relay without `batch_size`: only one batch is drained per tick.
- Building the concurrency key by hand instead of `tenant_concurrency_key`.
- Registering with `hatchet.client.task(input_validator=Model)` directly: the SDK then
  validates before the wrapper, so invalid input is retried and its values reach the
  orchestrator's error text. Use `HatchetAdapter.task`.
- Configuring the connection through `HATCHET_CLIENT_*` variables: they are ignored for
  addresses and TLS; use the `PAPITA_HATCHET_*` settings.
- Starting a worker in the web process; run workers as their own deployment.
