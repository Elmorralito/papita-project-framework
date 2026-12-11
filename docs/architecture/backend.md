# Backend platform (`papita-platform`)

Import name is `papita`. It requires Python 3.12 or later; apps run 3.14.

## `papita.core` (always installed)

| Module | Contents |
|---|---|
| `settings` | `PlatformSettings` base; guards: `require_secret(min_len)`, `reject_placeholder`, `https_redirect_uri`, `forbid_wildcard_origins`; `environment` enum (`local`, `ci`, `preprod`, `prod`) with `is_production` |
| `errors` | `PlatformError(code, http_status, message, details, expose)`, standard subclasses, `ErrorRegistry` |
| `logging` | `JsonFormatter`, `RedactingFilter` (JWT, bearer, DSN passwords, API-token prefixes, custom patterns), `ContextFilter`, `configure_logging()` |
| `context` | ContextVars: `correlation_id`, `idempotency_key`, `tenant_id`, `principal_id`; `bind()` context manager |
| `pagination` | `PageRequest(limit ≤ max, cursor)`, `PageResult[T]`, cursors encoded as base64url JSON with an optional HMAC so they can't be tampered with |
| `search` | Filter syntax: `author:me`, `created:>=YYYY-MM-DD`, `deleted:true`; the text-matching helper escapes `%` and `_` |

## `papita.web` (extra `fastapi`)

`create_app(settings, *, routers, health_checks, error_registry, lifespan, cors, csrf, trusted_proxies)` installs this middleware, outermost first:

1. `CorrelationMiddleware`: accepts the inbound `X-Correlation-ID` only if it matches `^[A-Za-z0-9._-]{8,128}$`; otherwise it generates one.
2. `BodySizeLimitMiddleware`: byte-accurate limit, default 1 MiB.
3. `SecurityHeadersMiddleware`: `nosniff`, `Referrer-Policy`, `X-Frame-Options: DENY`, `Permissions-Policy`, HSTS when production, `Cache-Control: no-store` on `/api`.
4. `TrustedHostMiddleware`: required outside local and CI.
5. CORS: off by default; an explicit origin list only, never `*` with credentials.
6. `CookieCsrfMiddleware` (optional): applies to unsafe methods that carry cookie auth and rejects `Sec-Fetch-Site: cross-site` and mismatched Origin/Referer. Requests authenticated with a Bearer token are exempt.
7. `MetricsMiddleware`: Prometheus histogram per route template, never per raw path.

The rest of the web layer:

- **Error handlers** cover `PlatformError` plus registered types, `RequestValidationError` (422 with field `details`), `HTTPException` and a catch-all (500 with no internal message). Every response uses `{"error": {"error_code", "message", "details", "correlation_id"}}`.
- **`client_ip(request, trusted_proxies)`** reads `X-Forwarded-For` from right to left and stops at the first address that is not a trusted proxy. If the immediate peer is untrusted, the header is ignored.
- **Health:** `/health/live` always responds; `/health/ready` runs the registered checks with a timeout each. Neither leaks per-tenant data.
- **`/metrics`** is served on a separate port or path, so ingress can block it and the API proxy scrape can still reach it.

## `papita.data` (extra `sqlalchemy`)

- **Model building blocks:** `Base` with the constraint naming convention; mixins `TimestampMixin` (`created_at`, `updated_at`), `AuditMixin` (`created_by_id`), `SoftDeleteMixin` (`deleted_at` + `is_deleted` hybrid) and `TenantOwnedMixin`. The tenant mixin gives a composite primary key `(tenant_id, id)` and a helper for composite foreign keys.
- **Engine:** `build_engine(url)` refuses an empty URL. There is no SQLite fallback.
- **`UnitOfWork`:** `commit_mode = "commit" | "flush"` and `after_rollback` hooks (used to re-bind the tenant).
- **Tenancy:**
  - `TenancyConfig(mode, app_role, setting_name)`.
  - `bind_tenant(session, tenant_id)` runs `SET LOCAL ROLE <app_role>` and `set_config(setting, id, true)`; identifiers are validated against `^[a-z_][a-z0-9_]{0,62}$`.
  - `tenant_session(...)` / `unscoped_session(reason=...)` are two distinct factories. An unscoped session must give a reason, which is logged.
- **Migration helpers:**
  - `create_app_role(op, cfg)` (`NOLOGIN NOBYPASSRLS`) and `grant_app_role(op, cfg, tables, privileges)`.
  - `enable_tenant_rls(op, table, cfg)` runs `ENABLE`, `FORCE` and creates the `tenant_isolation` policy with both `USING` and `WITH CHECK`.
  - `make_append_only(op, table, cfg)` adds BEFORE UPDATE/DELETE triggers plus a BEFORE TRUNCATE statement trigger, and **revokes UPDATE/DELETE/TRUNCATE from the app role**.
- **Testing:** `assert_rls_coverage(conn, cfg, exclude=())` fails when any table with a `tenant_id` column lacks `relrowsecurity`, `relforcerowsecurity` or a policy.
- **Idempotency:** `IdempotencyRecord` is keyed by `(tenant_id, principal_id, method, route_template, key)` and stores the request hash, status, body and `expires_at`. `PostgresIdempotencyStore` takes an advisory transaction lock, saves in the same transaction as the domain write, replays the stored response, returns 409 when the same key arrives with a different payload, and has a `purge_expired()` job.
- **Outbox:** `OutboxEventMixin` and `OutboxWriter` stamp each event with the correlation and idempotency context. `OutboxRelay(sink, batch, max_attempts, backoff)` claims rows with `FOR UPDATE SKIP LOCKED` per tenant, delivers at least once, and dead-letters after `max_attempts`.

## `papita.auth` (extra `auth`)

- **`TokenService(keys: dict[purpose, KeySpec])`:** each purpose (`access`, `selection`, `refresh`, and so on) has its own secret or key, audience, TTL and algorithm, from the allowlist `HS256 | RS256 | ES256`. `verify` requires `exp`, `iat`, `iss`, `aud`, `sub` and `jti`, so a selection ticket can never be accepted as an access token.
- **`OidcIdTokenVerifier(issuer, audience, jwks_url, algorithms=("RS256",), require_email_verified=True, leeway=30)`:** a cached JWKS client. `OidcProviderConfig` and the PKCE helpers live here too; Cognito and Google are just configurations.
- **`api_tokens`:** `generate(prefix)` returns the plaintext once; only its SHA-256 is stored. `verify` compares in constant time against a dummy hash when the token is missing.
- **`passwords`:** `Argon2PasswordHasher` with rehash-on-login.
- **RBAC:**
  - `PermissionCatalog` with read/write expansion.
  - `Grant(principal, role, scope_id)`; the scope tree comes from a `ScopeResolver` protocol, and roles in `tenant_wide_roles` apply to the whole tenant.
  - `Authorizer(grants: GrantRepository, catalog, resolver)` checks **live** grants on every call. A JWT roles claim is never consulted.
- **`Principal`:** a frozen dataclass with `subject`, `tenant_id`, `session_id` and `auth_method`. Route dependencies receive this object, never raw claims.

## `papita.redis` (extra `redis`)

- `KeyBuilder(app, env)` produces keys of the form `papita:<app>:<env>:...` and validates the segments.
- `VersionedCache`: cache-aside, invalidated by an INCR on a per-tenant namespace counter.
- `SlidingWindowRateLimiter` (Lua over a sorted set) with `FailurePolicy.OPEN | CLOSED`. Auth endpoints default to `CLOSED`.
- `RedisIdempotencyStore`: body digest, pending lock with TTL, mismatch detection → 409.
- `RedisSessionStore`: sliding idle timeout, absolute cap, concurrent-session cap (Lua), revoke and revoke-all. **Fails closed** on errors.
- The docs require separate logical databases (or a key prefix plus `volatile-*` eviction) for security state, so the cache can never evict the revocation list.

## `papita.plugins`

- `PluginRegistry[T](group, allowlist_env)`: loads entry points, validates each against a `PluginManifest`, selects by priority, is thread-safe, and logs failures without crashing.
- Ingestion ports `Source`, `Parser` and `Sink`; `IngestionRunner` runs fetch → parse → validate → persist → acknowledge and returns a `RunResult` with an error taxonomy. `DeadLetter` redacts card numbers, tokens and control/bidirectional-override characters, and reduces email bodies to a hash.

## `papita.ai` (extra `ai`)

- An `AIAdapter` protocol with an OpenAI-compatible adapter and an Ollama adapter; `AdapterRegistry` is built from settings.
- `RetryPolicy`: exponential backoff with jitter, retrying only errors classified as retryable.
- `validate_outbound_url(url, *, allowed_hosts, allow_private, allow_loopback, allow_http, allowed_ports, resolver)`: requires https unless `allow_http`, refuses userinfo, **resolves DNS and checks every address**, always blocks link-local and cloud metadata addresses, and blocks loopback (`allow_loopback`) and private ranges (`allow_private`) unless opted in separately. The connection is then pinned to the resolved IP to defeat DNS rebinding.
- `AdvisoryResult[T]` wraps every model output with `advisory=True`; apps must convert it explicitly in order to act on it.
- `SidecarAuth`: the AI sidecar refuses to start without a shared secret of at least 32 characters, then compares it in constant time (fail closed).

## `papita.crypto` (extra `crypto`)

`KeyRing.from_secrets(primary, *previous, info=b"papita:<purpose>")` derives Fernet keys with HKDF-SHA256 and provides `encrypt`, `decrypt` and `rotate(token)`, using MultiFernet. Each purpose has its own `info`, so one secret never feeds two uses.

## `papita.jobs` (extra `hatchet`)

- `PollingWorker(task, interval, jitter, stop_event)` as the fallback.
- `run_outbox_relay(...)`.
- `HatchetAdapter`, loaded lazily, with helpers for a per-tenant concurrency key and for marking invalid input as `NonRetryable`. The orchestrator endpoint and token come from settings only.

## `papita.mcp` (extra `mcp`)

- `ToolClass = READ | WRITE | DESTRUCTIVE`; `@tool(cls)` records the class, wraps the result in the envelope `{ok, data, warnings, meta{tool, tool_class, duration_ms}}`, and enforces `confirm`, plus `reason` and `plan_only` for destructive tools.
- `redact()` handles secret-looking keys.
- `PlanStore`: immutable plans with a canonical-JSON SHA-256 digest, a precondition, a TTL and a diff.
- `approve_cli`: refuses to run without a TTY, makes the operator retype the digest prefix, and issues an HMAC grant bound to every plan field plus a one-time nonce.
- `AuditLog`: append-only, hash-chained JSONL, verifiable with `verify_chain()`.
- `smoke` helpers.

## `papita.cli`

- `papita doctor secrets [paths]`: scans for RFC1918 and CGNAT addresses, `*.ts.net` names, email addresses, AWS resource-ID shapes, private keys, high-entropy strings and local machine paths (`/Users/<name>/`, `/home/<name>/`, `C:\Users\<name>`), using an allowlist file. CI uses it as a second line of defence after gitleaks.
- `papita doctor project`: checks the `.papita/*.yaml` schemas, required files and pinned workflow refs.
- `papita hub-snippets <app>`: prints the Argo CD Applications (preprod auto-sync, prod manual) and the secret-store paths to create, with placeholders, for human review. It **never applies anything**.
- `papita versions list|check|set`: discovers every `pyproject.toml`, `package.json` and `Chart.yaml` with a static version, checks they agree, and stamps a new version in place.
- `papita release plan|prepare`: computes the next SemVer from Conventional Commits, updates the manifests and `CHANGELOG.md`, and creates the release commit and annotated tag locally ([releasing.md](../releasing.md)).
