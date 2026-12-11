# ADR-0002: One Python distribution with extras

**Status:** Accepted

## Context

There are about ten backend concerns, and each would need its own version and lockfile if it were a separate distribution. Apps target Python 3.14, but the libraries must also install on older supported interpreters, and the tooling standard is Poetry.

## Decision

- **Distribution:** `papita-platform`, imported as `papita`.
- **Optional extras:** `fastapi`, `sqlalchemy`, `postgres`, `auth`, `redis`, `ai`, `crypto`, `hatchet`, `mcp`, `metrics`, `testing`, plus `all`.
- **Python:** `requires-python = ">=3.12"`. CI tests 3.12 and 3.14. Code avoids syntax that only exists in 3.14 (for example `except A, B:`).
- **Tooling:** Poetry with the lockfile committed.
- **Lint:** ruff (a broad rule set), mypy strict on `papita.*`, and interrogate at 80% or more.
- **Imports:** `papita.core` imports only pydantic and pydantic-settings (the two base dependencies). Subpackages import their extras lazily through `papita.core._optional.require("redis", extra="redis")`, which raises an `ImportError` explaining which extra to install.

## Consequences

- One version to pin.
- Tests cover parts of the lazy-extra contract: some subpackages (jobs, MCP) are checked to raise `MissingExtraError` when their extra is absent, and importing `papita.jobs` is checked to load no optional dependency. The `papita.core` import allowlist and the ban on importing another subpackage's private modules are review rules; no test enforces them yet.
