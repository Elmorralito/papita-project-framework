"""Background jobs: a polling worker, outbox relay wiring and a thin Hatchet adapter.

Imports neither SQLAlchemy nor ``hatchet_sdk``; they load lazily from
:func:`build_outbox_relay` (extra ``sqlalchemy``) and :class:`HatchetAdapter` (extra ``hatchet``).
"""

from papita.jobs.errors import InvalidJobInputError
from papita.jobs.hatchet import (
    TENANT_ID_PATTERN,
    HatchetAdapter,
    HatchetSettings,
    TenantJobInput,
    deferred_input_validator,
    non_retryable_on_invalid_input,
    tenant_concurrency_key,
)
from papita.jobs.outbox import RelayLike, build_outbox_relay, run_outbox_relay
from papita.jobs.polling import PollingWorker, PollTask

__all__ = [
    "TENANT_ID_PATTERN",
    "HatchetAdapter",
    "HatchetSettings",
    "InvalidJobInputError",
    "PollTask",
    "PollingWorker",
    "RelayLike",
    "TenantJobInput",
    "build_outbox_relay",
    "deferred_input_validator",
    "non_retryable_on_invalid_input",
    "run_outbox_relay",
    "tenant_concurrency_key",
]
