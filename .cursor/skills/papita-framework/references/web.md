# `papita.web`

Extra: `papita-platform[fastapi]` (plus `[metrics]` for Prometheus). The FastAPI app factory
and the security middleware every service shares.

## Use it for

- Building the ASGI app with the platform middleware and envelope error handlers.
- Liveness/readiness endpoints and Prometheus metrics labelled by route template.
- Reading the client IP safely behind proxies and requiring idempotency keys.

## Quick start

```python
from fastapi import APIRouter
from papita.web import create_app, HealthRegistry, IdempotencyKey, CsrfConfig

router = APIRouter(prefix="/v1/items")


@router.post("", status_code=201)
def create_item(body: ItemIn, key: IdempotencyKey, uc: CreateItem = Depends(create_item_uc)) -> ItemOut:
    return uc.execute(body, idempotency_key=key)


health = HealthRegistry()
health.add("db", check_database, timeout=2.0, critical=True)

app = create_app(
    settings,
    routers=[router],
    health=health,
    error_registry=registry,
    csrf=CsrfConfig(
        cookie_names=frozenset({"session"}), trusted_origins=frozenset({"https://app.example.com"})
    ),
)
```

## Key APIs

| Name | Purpose |
|---|---|
| `create_app(settings, *, routers, api_prefix="/api", health, error_registry, csrf, lifespan, metrics="port"\|"route"\|"off", metrics_port=9100, title, version)` | Builds the app. Middleware, outermost first: correlation → body limit → security headers → trusted host → CORS → cookie CSRF → metrics |
| `IdempotencyKey` / `idempotency_key` | Dependency that requires a valid `Idempotency-Key` on unsafe routes |
| `ClientIp` / `client_ip` | Client IP from `X-Forwarded-For`, read right to left, only through `trusted_proxies` |
| `HealthRegistry`, `health_router` | `/health/live` (always 200) and `/health/ready` (503 when a critical check fails) |
| `CsrfConfig` | Cookie-authenticated unsafe requests must come from a trusted origin |
| `SecurityHeadersConfig` | nosniff, frame-deny, referrer policy, HSTS in hardened environments, `no-store` on the API |
| `install_error_handlers` | Envelope handlers (used by `create_app`; call it yourself only for custom apps) |

## Invariants

- Build apps with `create_app`; do not add middleware that duplicates correlation ids, body
  limits, security headers, CORS or CSRF.
- Every unsafe route depends on `IdempotencyKey` unless it is listed in the route-policy
  test's `allow` (login, logout, webhooks with their own replay protection).
- Routers validate input, authorize, map schemas and call one use case; no SQL, no
  transactions, no business rules.
- CORS origins are explicit; `*` is rejected. Cookie auth needs `CsrfConfig`.
- Metrics stay off the public port (`metrics="port"`), or behind the ingress block when
  `metrics="route"`.
- Readiness checks never expose per-tenant data or counts.

## Extension points

- `routers=[...]`, `lifespan=` for startup/shutdown, `health.add(...)` per dependency.
- Register domain exceptions in the `ErrorRegistry` you pass in.

## Verify

```bash
poetry run pytest -q tests/presentation tests/test_routes_policy.py
# route policy test:
#   assert_unsafe_routes_use_dependency(app, idempotency_key, allow={"/api/v1/auth/login"})
```

## Common mistakes

- `async def` routes that call blocking code; use `def` unless everything inside is async.
- Reading `request.client.host` or `X-Forwarded-For` directly; use `ClientIp`.
- Raising `HTTPException` from use cases; raise `PlatformError` subclasses.
