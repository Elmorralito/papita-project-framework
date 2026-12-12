# `papita.core`

Always installed (`papita-platform`, depends only on pydantic). Every other component builds
on it.

## Use it for

- Service settings with fail-fast guards (`PlatformSettings` and its validators).
- Domain errors that render as the standard envelope (`PlatformError`, `ErrorRegistry`).
- Request context (correlation id, tenant, principal) and JSON logs that redact secrets.
- Opaque, tamper-evident pagination cursors and the shared search syntax.
- The idempotency contract that the Postgres and Redis stores implement.
- Money: priced lines, percent discounts and taxes, document totals checks, strict number parsing.
- PATCH bodies that can clear nullable fields without `clear_<field>` flags.

## Quick start

```python
from pydantic import SecretStr, field_validator
from papita.core import PlatformSettings, NotFoundError, ErrorRegistry
from papita.core.settings import require_secret


class Settings(PlatformSettings):
    model_config = PlatformSettings.model_config | {"env_prefix": "DEMO_"}
    signing_secret: SecretStr

    @field_validator("signing_secret")
    @classmethod
    def _secret(cls, value: SecretStr) -> SecretStr:
        return require_secret(value, name="signing_secret")


class ItemNotFound(NotFoundError):
    code = "ITEM_NOT_FOUND"


registry = ErrorRegistry()
registry.register(KeyError, http_status=404, code="ITEM_NOT_FOUND")  # third-party exceptions
```

## Key APIs

| Module | Names |
|---|---|
| `settings` | `PlatformSettings`, `Environment` (`local`, `ci`, `preprod`, `prod`; `is_production`, `is_hardened`), `require_secret`, `reject_placeholder`, `https_redirect_uri`, `forbid_wildcard_origins` |
| `errors` | `PlatformError` and `BadRequestError`, `UnauthorizedError`, `ForbiddenError`, `NotFoundError`, `ConflictError`, `ValidationFailedError`, `RateLimitedError`, `ServiceUnavailableError`; `ErrorRegistry`, `error_body` |
| `context` | `bind(**values)` context manager, `snapshot()`, `new_correlation_id()`, `ensure_correlation_id()` |
| `logging` | `configure_logging()`, `JsonFormatter`, `RedactingFilter`, `ContextFilter`, `redact()` |
| `pagination` | `PageRequest`, `PageResult[T]`, `encode_cursor` / `decode_cursor` (HMAC with `key=`) |
| `search` | `parse_search("author:me created:>=2026-01-01 text")`, `escape_like()` |
| `idempotency` | `IdempotencyScope`, `request_hash`, `StoredResponse`, `IdempotencyStore`, `run_idempotent` |
| `money` | `parse_decimal(text, decimal_separator=, group_separator=)`, `parse_percent`, `Percent`, `PricedLine` (`net_unit_price`, `net_subtotal`, `tax_amount`, `total`, `with_changes`, `from_net_unit_price`), `Tolerance`, `explain_line_total`, `single_remaining_percent`, `line_tax_total`, `reconcile_totals` -> `TotalsCheck`, `InvalidAmountError` |
| `patch` | `PatchModel` (`not_clearable`, `changes()`, `cleared()`, `is_set()`, `apply_to()`) |

## Invariants

- Settings come from environment variables only (`env_file=None`); never load `.env` in code.
- Hardened environments (`preprod`, `prod`) must set `allowed_hosts`; prod refuses API docs.
- Secrets are `SecretStr`, validated with `require_secret()` (length and placeholder checks).
- Raise `PlatformError` subclasses (or register third-party exceptions); never return error
  dicts by hand and never put internals in `message`. Use `expose=False` details for logs.
- Cursors handed to clients are signed (`key=`) when they encode anything a user must not
  forge.
- Money is `Decimal` end to end; never `float`. Parse user or document text with an explicit
  format (`parse_decimal`), store the gross unit price and derive net amounts (`PricedLine`).
- PATCH schemas subclass `PatchModel`: absent means unchanged, `null` means clear.
- Escape user text with `escape_like()` before `LIKE`/`ILIKE`.

## Extension points

- Subclass `PlatformSettings` per app; override `model_config["env_prefix"]`.
- One `ErrorRegistry` per app for domain and third-party exception types.
- Extra redaction patterns: `configure_logging(..., extra_rules=[RedactionRule(...)])`.

## Verify

```bash
poetry run pytest -q tests/ -k "settings or errors"
papita doctor secrets
```

## Common mistakes

- Logging a settings object: use `settings.public_summary()`.
- Catching `Exception` and returning 500 yourself; let the envelope handler do it.
- Putting user input into `PlatformError.message`.
