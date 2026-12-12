# `papita.redis`

Extra: `papita-platform[redis]`. Validated key names, a versioned tenant cache, a
sliding-window rate limiter, an idempotency store and server-side sessions. Every
component takes a synchronous client satisfying `RedisClient` (`redis.Redis` does) and a
`KeyBuilder`; every stateful operation is one atomic Lua script.

## Use it for

- Cache-aside reads per tenant with O(1) namespace invalidation.
- Brute-force and quota limits across replicas (several tiers, one atomic hit).
- Idempotent handling of unsafe requests whose effects are not in Postgres.
- Server-side sessions with sliding idle timeout, absolute cap, concurrency cap and
  immediate revocation.

## Quick start

```python
from datetime import timedelta
import redis
from papita.redis import (
    FailurePolicy,
    KeyBuilder,
    RateLimitTier,
    RedisSessionStore,
    SlidingWindowRateLimiter,
    VersionedCache,
    raise_if_limited,
)

cache_client = redis.Redis.from_url(settings.cache_redis_url.get_secret_value())  # may evict
state_client = redis.Redis.from_url(settings.state_redis_url.get_secret_value())  # noeviction instance
keys = KeyBuilder("example-api", "prod")

cache = VersionedCache(cache_client, keys, ttl=timedelta(minutes=5))
page = cache.get_or_set(tenant_id, "items", {"page": 1}, lambda: repo.list_items(page=1))
cache.invalidate(tenant_id, "items")  # after the write's transaction commits

login_limiter = SlidingWindowRateLimiter(
    state_client,
    keys,
    5,
    60,
    failure_policy=FailurePolicy.CLOSED,
    name="login",
    extra_tiers=[RateLimitTier(20, 3600)],
)
raise_if_limited(login_limiter.hit(f"login:{client_ip}"))  # RateLimitedError (429)

sessions = RedisSessionStore(
    state_client,
    keys,
    idle_timeout=timedelta(minutes=30),
    absolute_timeout=timedelta(hours=12),
    max_sessions_per_principal=5,
)
sid = sessions.create(user_id, tenant_id, {"mfa": True})
record = sessions.touch(sid)  # None -> 401; ServiceUnavailableError -> 503
sessions.revoke_all(user_id)  # password change, deactivation
```

Idempotency for effects outside the database:

```python
from papita.core.idempotency import NO_TENANT, IdempotencyScope, StoredResponse, request_hash
from papita.redis import RedisIdempotencyStore, run_idempotent_releasing

store = RedisIdempotencyStore(state_client, keys, ttl_seconds=86_400, pending_ttl_seconds=120)
scope = IdempotencyScope(
    tenant_id=principal.tenant_id or NO_TENANT,
    principal_id=principal.subject,
    method="POST",
    route="/v1/notifications",
    key=idempotency_key,
)


def execute() -> StoredResponse:
    return StoredResponse(status_code=202, body=notifier.send(body))


response, replayed = run_idempotent_releasing(
    store, scope, request_hash(body.model_dump(mode="json")), execute
)
```

## Key APIs

| Name | Purpose |
|---|---|
| `KeyBuilder(app, env, *, prefix="papita", cluster_hash_tag=False)` | `build(*segments)`, `tenant(tenant_id, *parts)` under `<prefix>:<app>:<env>` |
| `validate_segment(segment, *, what)`, `digest_segment(value)`, `SEGMENT_PATTERN` | Segments are 1-128 chars of `[A-Za-z0-9_.-]`; free-form values go through the digest |
| `VersionedCache(client, keys, ttl, *, serializer=json, version_ttl=timedelta(days=7))` | `get_or_set(tenant_id, namespace, key, loader, *, ttl=None)` (string and mapping keys never share an entry), `invalidate(tenant_id, namespace, *namespaces)` → `bool`, `current_version`; `version_ttl` is reset by `invalidate`, not by reads |
| `SlidingWindowRateLimiter(client, keys, limit, window_seconds, *, failure_policy=FailurePolicy.OPEN, name="default", extra_tiers=(), clock=time.time)` | `hit(key)` → `RateLimitDecision(allowed, remaining, retry_after_seconds, degraded)`; `reset(key)` → `bool` |
| `RateLimitTier(limit, window_seconds)`, `FailurePolicy.OPEN \| CLOSED`, `raise_if_limited(decision)` | Extra tiers need distinct windows; denied → `RateLimitedError` with `Retry-After` |
| `RedisIdempotencyStore(client, keys, ttl_seconds=86_400, pending_ttl_seconds=120)` | Implements the core `IdempotencyStore` (`begin`, `complete`); `begin_claim(scope, req_hash)` → `(replay, claim_id)`, `complete(..., *, claim_id=None)`, `abandon(scope, req_hash, claim_id)` → `bool` (only releases that exact claim) |
| `run_idempotent_releasing(store, scope, req_hash, execute)` | `(response, replayed)`; abandons its own pending claim when `execute` raises, never a newer one |
| `RedisSessionStore(client, keys, idle_timeout, absolute_timeout, max_sessions_per_principal=None, *, clock=time.time)` | `create(principal_id, tenant_id, metadata=None)` → id; `touch(id)` → `SessionRecord \| None`; `revoke`, `revoke_all` |
| `SessionRecord` | `principal_id`, `tenant_id`, `created_at`, `expires_at`, `absolute_expires_at`, `metadata` (id hidden from `repr`) |
| `RedisClient`, `LuaScript(source)` | Client protocol (`get`, `set`, `eval`, `evalsha`); EVALSHA with EVAL fallback |

## Invariants

- Sessions, the principal session index, idempotency records and rate-limit buckets are
  security state: keep them on a dedicated instance with `maxmemory-policy noeviction`
  (the policy is per instance, not per logical database). Never `volatile-*`: every key
  here has a TTL, so `volatile-*` evicts exactly these keys. Never `allkeys-*`. Eviction
  policies belong only on cache-only instances. Use TLS (`rediss://`) and ACL credentials
  from settings; never log the URL.
- Sessions fail closed: `touch` returning `None` means unauthenticated, and
  `ServiceUnavailableError` propagates as 503. Never catch it to let a request through.
  Call `touch` on every request (that is how a token's `sid` gets revoked).
- Authentication, password reset and OTP limiters use `FailurePolicy.CLOSED`; call
  `reset(key)` only after a successful login.
- Build every key with `KeyBuilder` (`tenant()` for tenant data); raw emails, ids or tokens
  never appear in key names. Principal ids are unique across tenants, or pass
  `f"{tenant_id}/{user_id}"`.
- The cache is never a source of truth: never cache grants, session validity or other
  authorization inputs, and keep the `json` serializer (never `pickle`). Call
  `invalidate` after the write's transaction commits, never inside it (a concurrent read
  could otherwise re-cache the pre-commit value).
- With the Redis store use `run_idempotent_releasing`, and set `pending_ttl_seconds` above
  the slowest execution. Effects written to Postgres use `PostgresIdempotencyStore` in the
  same transaction instead.

## Extension points

- `Serializer` protocol (`dumps` / `loads`) for data-only codecs; `clock=` on the limiter
  and session store for tests.
- `extra_tiers` and `name` for independent limiters; `LuaScript` for your own atomic
  scripts, with every touched key passed in `KEYS`.
- Redis Cluster: `KeyBuilder(..., cluster_hash_tag=True)` so multi-key scripts stay in one
  slot.

## Verify

```bash
poetry run pytest -q tests/ -k "redis or cache or rate_limit or session"
# tests run on fakeredis.FakeRedis(server=fakeredis.FakeServer()) (fakeredis[lua]);
# keep one that makes every command raise and asserts touch() raises ServiceUnavailableError.
```

## Common mistakes

- `except ServiceUnavailableError: return None` around `touch`, or treating it as valid.
- Using `papita.core.idempotency.run_idempotent` with the Redis store; a failed request
  then blocks retries until the pending TTL expires.
- Calling `abandon` / `complete` by hand without the `claim_id` from `begin_claim`; use
  `run_idempotent_releasing`, which threads it through.
- Putting security state on an instance with a `volatile-*` or `allkeys-*` policy.
- Keys from f-strings with user input instead of `KeyBuilder` and `digest_segment`.
- Rate-limiting on `ClientIp` without handling `None`, so every unknown client shares one
  bucket; or on a raw `X-Forwarded-For` value.
- Calling these synchronous clients from `async def` routes.
