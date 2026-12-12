# ADR-0006: Idempotency port

**Status:** Accepted

## Context

- Storing the key and response in the database, in the same transaction as the domain write, is the only way to make "done" and "recorded" atomic.
- A key scoped only by tenant lets a replay return the response of a different endpoint or user.
- A cache-based store (Redis) with a body digest handles effects outside the database, but it is not transactional with a database write.
- A proxy that invents a key when the client sends none breaks retry safety, because each retry gets a new key.

## Decision

- **Port:** `IdempotencyStore` with two implementations, `PostgresIdempotencyStore` (preferred when the effect is a database write) and `RedisIdempotencyStore` (for effects outside the database).
- **Scope:** a key is identified by `(tenant, principal, method, route_template, key)`. `IdempotencyScope` rejects values longer than the storage columns (tenant 64, principal 128, method 8, route 256, key 128 characters). The request hash is the SHA-256 of the canonical JSON body plus the path parameters.
- **Replay rules:** the same key with the same hash replays the stored status and body. The same key with a different hash returns 409 `IDEMPOTENCY_KEY_REUSED`. A request still in flight returns 409 `IDEMPOTENCY_IN_PROGRESS`; the Postgres store detects this with a non-blocking `pg_try_advisory_xact_lock` rather than waiting for the first request to finish.
- **Retention:** the default TTL is 24 hours, with a purge job.
- **BFF and clients:** the BFF never invents a key. Clients create one key per logical submit and reuse it on retries.
