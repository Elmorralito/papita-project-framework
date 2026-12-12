# ADR-0003: Hexagonal backend by default

**Status:** Accepted

## Context

A four-layer hexagonal design keeps domain logic testable, but only while the boundaries are enforced: without a test, application code gradually starts importing infrastructure, and loosely layered "façade" designs let data frames, ORM models and services blur into each other. Tests that parse the code (AST) catch these imports at review time.

## Decision

The template generates these layers:

- `domain/`: pure Python.
- `application/`: ports (Protocols) and use cases.
- `infrastructure/`: adapters, mostly thin wrappers over `papita.*`.
- `presentation/`: FastAPI routers.

`papita.testing.architecture` provides `assert_layer_imports(package, rules)`. The template ships three tests:

- the domain may not import frameworks;
- the application layer may not import infrastructure or presentation;
- every unsafe-method route must use the idempotency dependency, with an allowlist for exceptions.

Wiring happens in feature-scoped provider modules (`presentation/providers/<feature>.py`), never in one large `deps.py`.

## Consequences

- There is more upfront structure for tiny apps. A simple layout, which would keep the domain-purity test, is not a `copier` answer yet: the template offers only the hexagonal layout.
