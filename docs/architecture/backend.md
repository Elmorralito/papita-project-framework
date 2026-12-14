# Backend platform (`papita-platform`)

Import name is `papita`. It requires Python 3.12 or later; apps run 3.14.

## `papita.core` (always installed)

| Module | Contents |
|---|---|
| `settings` | `PlatformSettings` base; guards: `require_secret(min_length)`, `reject_placeholder`, `https_redirect_uri`, `forbid_wildcard_origins` (exact `scheme://host[:port]` origins only); `environment` enum (`local`, `ci`, `preprod`, `prod`) with `is_production` and `is_hardened` (preprod and prod) |
| `errors` | `PlatformError(message, *, code, http_status, details, expose, headers)`, standard subclasses, `ErrorRegistry`. With `expose=False` neither the message nor `details` reach the client |
| `logging` | `JsonFormatter`, `RedactingFilter` (JWT, bearer, DSN passwords, quoted and unquoted secret-like `key=value` pairs, API-token prefixes, custom patterns; applied to the message and to `extra=` values, including nested dict/list values, where anything under a secret-named key such as `password`, `authorization`, `cookie`, `set-cookie` or `proxy-authorization` is masked), `RedactingFormatter` (plain text, redacts tracebacks), `ContextFilter`, `configure_logging(extra_rules=...)` (custom patterns reach the message, extras and tracebacks in both formatters) |
| `context` | ContextVars: `correlation_id`, `idempotency_key`, `tenant_id`, `principal_id`; `bind()` context manager |
| `pagination` | `PageRequest(limit ≤ max, cursor)`, `PageResult[T]`, cursors encoded as base64url JSON with an optional HMAC so they can't be tampered with |
| `search` | Filter syntax: `author:me`, `created:>=YYYY-MM-DD`, `deleted:true`; the text-matching helper escapes `%` and `_` |
| `money` | Exact `Decimal` money (floats rejected, `ROUND_HALF_UP`): `parse_decimal` / `parse_percent` with an explicit decimal and group separator (never guessed), `Percent` field type (0..100, fits `NUMERIC(5, 2)`); `PricedLine` (quantity, *gross* unit price, discount %, tax %) with net price, subtotals, tax and total, and `with_changes` corrections that never discount twice; `Tolerance`; `explain_line_total` (which discount/tax reading reconciles a printed line total, simplest first); `reconcile_totals` (lines + tax + adjustments vs payable, reporting which explanation matched) |
| `patch` | `PatchModel`: PATCH bodies with JSON Merge Patch semantics (absent = unchanged, `null` = clear), so schemas need no `clear_<field>` flags; rejects empty bodies, unknown fields and `null` on `not_clearable` fields; `changes()`, `cleared()`, `apply_to()` |

## `papita.web` (extra `fastapi`)

`create_app(settings, *, routers=(), api_prefix="/api", health=None, error_registry=None, csrf=None, lifespan=None, metrics="port", metrics_port=9100, title=None, version="0.1.0")` builds the app. CORS origins, allowed hosts, trusted proxies and the body limit come from `settings` (`cors_origins`, `allowed_hosts`, `trusted_proxies`, `max_body_bytes`). It installs this middleware, outermost first:

1. `CorrelationMiddleware`: accepts the inbound `X-Correlation-ID` only if it matches `^[A-Za-z0-9._-]{8,128}$`; otherwise it generates one.
2. `BodySizeLimitMiddleware`: byte-accurate limit, default 1 MiB. Oversized bodies get 413 `PAYLOAD_TOO_LARGE`, whether they declare a `Content-Length` or are streamed chunked.
3. `SecurityHeadersMiddleware`: `nosniff`, `Referrer-Policy`, `X-Frame-Options: DENY`, `Permissions-Policy`, HSTS in hardened environments (preprod and prod), and CSP plus `Cache-Control: no-store` on paths under `api_prefix` (whole path segments, so `/apix` is not an API path).
4. `TrustedHostMiddleware`: required outside local and CI. A host outside `allowed_hosts` gets 400 `BAD_REQUEST` in the error envelope (`Invalid host header`), not Starlette's plain-text body. Paths under `/health` skip it, because kubelet probes send the pod IP as `Host`.
5. CORS: off by default; an explicit origin list only, never `*` with credentials.
6. `CookieCsrfMiddleware` (optional): applies to unsafe methods that carry one of the configured session cookies and rejects `Sec-Fetch-Site: cross-site` (and `same-site` unless allowed), an untrusted Origin/Referer, and a missing one unless `require_origin=False`. Any request without a session cookie is exempt, including Bearer-authenticated ones. `exempt_paths` match whole path segments.
7. `MetricsMiddleware`: Prometheus histogram per route template, never per raw path.

The rest of the web layer:

- **Error handlers** cover `PlatformError` plus registered types, `RequestValidationError` (422 with field `details`), `HTTPException` and a catch-all (500 with no internal message). Every response uses `{"error": {"error_code", "message", "details", "correlation_id"}}`.
- **`client_ip(request)`** (the `ClientIp` dependency) uses the app's `TrustedProxies(settings.trusted_proxies)`. It joins every `X-Forwarded-For` header line, reads the hops from right to left and stops at the first address that is not a trusted proxy. If the immediate peer is untrusted, the header is ignored.
- **Health:** `/health/live` always responds; `/health/ready` runs the registered checks with a timeout each (a hung synchronous check reports `timeout`). Neither leaks per-tenant data.
- **`/metrics`** is served on a separate port or path, so ingress can block it and the API proxy scrape can still reach it.

## `papita.data` (extra `sqlalchemy`)

- **Model building blocks:** `Base` with the constraint naming convention; mixins `TimestampMixin` (`created_at`, `updated_at`), `AuditMixin` (`created_by`, `updated_by`: principal ids), `SoftDeleteMixin` (`deleted_at` plus a plain `is_deleted` property, so queries must filter `deleted_at IS NULL` themselves) and `TenantOwnedMixin`. The tenant mixin gives a composite primary key `(tenant_id, id)`; `composite_fk(columns, parent_table)` builds the matching composite foreign key.
- **Engine:** `build_engine(url, *, pool_size=5, max_overflow=5, pool_recycle=1800, statement_timeout_ms=30_000, application_name=None, allow_sqlite=False)` refuses an empty URL and every backend except PostgreSQL. SQLite is accepted only with `allow_sqlite=True`, for local tooling (it has no RLS).
- **`UnitOfWork(session, *, mode="commit" | "flush")`:** commits (or only flushes, when the caller owns the outer transaction) on success and rolls back on error. Tenant re-binding does not depend on it: tenant sessions bind on every new transaction.
- **Tenancy:**
  - `TenancyConfig(mode=TenancyMode.MULTI, app_role="papita_app", setting_name="app.tenant_id", single_owner_tenant=..., unscoped_role=None)`; modes are `multi` and `single_owner`.
  - `bind_tenant(connection, tenant_id, config)` runs `SET LOCAL ROLE <app_role>` and `set_config(setting, id, true)`; identifiers are validated against `^[a-z_][a-z0-9_]{0,62}$`.
  - `TenantSessionFactory(session_factory, config)` offers `tenant_session(tenant_id=None)` (falls back to the context's tenant and re-binds on every transaction via an `after_begin` listener) and `unscoped_session(reason=...)`. An unscoped session must give a reason, which is logged. A missing tenant raises `TenantRequiredError` (401) and a malformed one `InvalidTenantError` (400).
- **Migration helpers** (each has a pure `*_sql` twin for review and tests):
  - `create_app_role(role="papita_app", *, member=None)` creates a `NOLOGIN NOBYPASSRLS` role, optionally grants it to the login user `member`, and fails if a role with that name already exists as a superuser or with `BYPASSRLS`.
  - `grant(table, role="papita_app", privileges=("SELECT", "INSERT", "UPDATE", "DELETE"))`.
  - `enable_tenant_rls(table, **kw)` (keywords `role`, `column`, `setting`, `policy`) runs `ENABLE`, `FORCE` and creates the `tenant_isolation` policy with both `USING` and `WITH CHECK`.
  - `make_append_only(table, *, revoke_from=("papita_app",))` adds BEFORE UPDATE/DELETE triggers plus a BEFORE TRUNCATE statement trigger, and **revokes UPDATE/DELETE/TRUNCATE from the listed roles**. Long table names get a hashed trigger-name stem so both names stay distinct within Postgres's 63-byte limit.
- **Testing:** `assert_rls_coverage(connection, *, schema="public", tenant_column="tenant_id", exempt=(), app_role="papita_app")` fails when any table with the tenant column lacks `relrowsecurity`, `relforcerowsecurity` or a policy that applies to `app_role` (or `PUBLIC`) and references the tenant column. It also fails on an unscoped permissive policy: one that applies to `app_role` directly, through a role it inherits, or via `PUBLIC`, and whose `USING` or `WITH CHECK` does not read the tenant column outside sub-selects (for example `USING (true)` or an `EXISTS (SELECT ...)` admin bypass). It also fails when no such table exists, which usually means a wrong schema or column name.
- **Idempotency:** `idempotency_table(metadata, name="idempotency_keys")` is keyed by `(tenant_id, principal_id, method, route, key)` and stores the request hash, status, body, headers and `expires_at`. `PostgresIdempotencyStore(session, table, *, ttl=24h)` takes a non-blocking advisory transaction lock (a concurrent duplicate gets 409 `IDEMPOTENCY_IN_PROGRESS`), saves in the same transaction as the domain write, replays the stored response, returns 409 `IDEMPOTENCY_KEY_REUSED` when the same key arrives with a different payload, and `purge_expired(session, table, *, batch=1000)` is the cleanup job.
- **Outbox:** `outbox_table(metadata, name="outbox_events")` and `OutboxWriter(session, table).add(topic, payload, *, delay=None)`, which stamps each event with the context's tenant and correlation id. `OutboxRelay(session_factory, table, publisher, *, batch_size=50, max_attempts=10, backoff=default_backoff)` claims pending rows across all tenants with `FOR UPDATE SKIP LOCKED`, delivers at least once (publishers must be idempotent on `event.id`), and dead-letters after `max_attempts`.

## `papita.auth` (extra `auth`)

- **`TokenService(keys: dict[purpose, KeySpec])`:** each purpose (`access`, `selection`, `refresh`, and so on) has its own secret or key, audience, TTL and algorithm, from the allowlist `HS256 | RS256 | ES256`. `verify` requires `exp`, `iat`, `iss`, `aud`, `sub` and `jti`, so a selection ticket can never be accepted as an access token.
- **`OidcIdTokenVerifier(issuer, audience, jwks_url, algorithms=("RS256",), require_email_verified=True, leeway=30)`:** a cached JWKS client. `verify(id_token, *, nonce=None)` requires a non-empty nonce whenever one is passed. `OidcProviderConfig.from_discovery(..., expected_issuer=...)` and the PKCE helpers live here too; any standards-compliant provider is just a configuration.
- **`api_tokens`:** `generate(prefix)` returns the plaintext once; only its SHA-256 is stored. `verify` compares in constant time against a dummy hash when the token is missing.
- **`passwords`:** `Argon2PasswordHasher` with rehash-on-login. Parameters may not go below the floors (`time_cost>=2`, `memory_cost>=19456` KiB, 16-byte hash and salt); `allow_weak=True` is for test suites only. Unknown accounts and unusable or malformed stored hashes still run a full dummy verification.
- **RBAC:**
  - `PermissionCatalog` with read/write expansion.
  - `Grant(principal_id, role, scope_id=None)`; the scope tree comes from a `ScopeResolver` protocol, and roles in `tenant_wide_roles` apply to the whole tenant.
  - `Authorizer(grants: GrantRepository, catalog, resolver, roles, tenant_wide_roles=frozenset())` checks **live** grants on every call. A JWT roles claim is never consulted.
- **`Principal`:** a frozen dataclass with `subject`, `tenant_id`, `session_id`, `auth_method`, and optional `scopes` (which only narrow) and `email`. Route dependencies receive this object, never raw claims.

## `papita.redis` (extra `redis`)

- `KeyBuilder(app, env)` produces keys of the form `papita:<app>:<env>:...` and validates the segments.
- `VersionedCache`: cache-aside, invalidated by an INCR on a per-tenant namespace counter.
- `SlidingWindowRateLimiter` (Lua over a sorted set) with `FailurePolicy.OPEN | CLOSED`. The default is `OPEN`; pass `FailurePolicy.CLOSED` for auth endpoints.
- `RedisIdempotencyStore`: body digest, pending lock with TTL, mismatch detection → 409. `begin_claim` returns a claim id; `complete(..., claim_id=)` and `abandon(scope, req_hash, claim_id)` only act on that exact claim, and `run_idempotent_releasing` abandons its own claim when the handler raises.
- `RedisSessionStore`: sliding idle timeout, absolute cap, concurrent-session cap (Lua), revoke and revoke-all. **Fails closed** on errors.
- Security state (sessions, the session index, idempotency records, rate-limit buckets) needs a dedicated Redis instance with `maxmemory-policy noeviction`, so a full instance makes writes error instead of silently dropping revocations or counters. The session and idempotency stores then fail closed; rate limiters follow their `FailurePolicy` (use `CLOSED` for auth). The policy is per instance, so a separate logical database on a shared instance is not enough. Every security key carries a TTL, which makes `volatile-*` policies evict exactly these keys. Eviction policies belong only on cache-only instances used by `VersionedCache`.

## `papita.plugins`

- `PluginRegistry[T](group, allowlist_env)`: loads entry points, validates each against a `PluginManifest`, selects by priority, is thread-safe, and logs failures without crashing.
- Ingestion ports `Source`, `Parser` and `Sink`; `IngestionRunner` runs fetch → parse → validate → persist → acknowledge and returns a `RunResult` with an error taxonomy. `DeadLetter` redacts card numbers, tokens and control/bidirectional-override characters; long or binary payloads are replaced by an HMAC-SHA256 digest plus length when a deployment `digest_key` is configured, or by their length only without one.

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
- `redact()` masks values under secret-named keys (fragments such as `password`/`token`, short names such as `pwd`/`card`/`cvv` only as whole key segments), bearer/JWT/PEM/DSN-password/provider-token strings, and card numbers (a digit run or integer that is entirely a Luhn-valid 13-19 digit number, plus an optional expiry/CVV tail), so long numeric ids stay visible.
- `PlanStore`: immutable plans with a canonical-JSON SHA-256 digest, a precondition, a TTL and a diff.
- `approve_cli`: refuses to run without a TTY, makes the operator retype the digest prefix, and issues an HMAC grant bound to every plan field plus a one-time nonce.
- `AuditLog`: append-only, hash-chained JSONL, verifiable with `verify_chain()`.
- `smoke` helpers.

## `papita.cli`

- `papita doctor secrets [--root DIR] [--staged]`: scans the tree (or, with `--staged`, the staged version of each staged file) for RFC1918, CGNAT and IPv6 unique-local addresses, `*.ts.net` names, email addresses, AWS account ids and ARNs, Cognito pool ids, AWS access keys, GitHub tokens, private keys, MAC addresses and local machine paths (`/Users/<name>`, `/home/<name>`, `C:\Users\<name>`), using `.papita/doctor-allowlist.txt` and `papita: allow-secret` line markers. It does no high-entropy detection: CI uses it as a second line of defence after gitleaks, which covers credentials.
- `papita doctor project [--root DIR]`: checks that the required files (`.papita/helm.yaml`, `.gitignore`, `README.md`) exist and warns about missing recommended ones; it does not validate file contents or schemas. It also checks that `.gitignore` ignores `.env`, that no `.env*` file is tracked, and that workflows pin actions to commit SHAs (Docker actions by digest), declare a top-level `permissions` block, and avoid `pull_request_target`, `secrets: inherit` and untrusted event data in `${{ }}` expressions.
- `papita hub-snippets <app>`: prints, per environment, a least-privilege Argo CD AppProject and an Application that tracks the `release/<env>` branch (preprod auto-sync; prod manual sync without the cascade-delete finalizer), plus the secret-store paths to create, with placeholders, for human review. It **never applies anything**.
- `papita gitops pin|check-commit`: `pin` writes `tag` and `digest` for image paths in a `values.<env>.image.yaml` pins file (strict YAML subset, atomic write); `check-commit` tells whether a commit only pins images, so release workflows can skip it.
- `papita versions list|check|set`: discovers every `pyproject.toml`, `package.json` and `Chart.yaml` with a static version, plus the `framework_version` default of `copier.yml`, checks they agree, and stamps a new version in place.
- `papita release plan|prepare`: computes the next SemVer from Conventional Commits, updates the manifests and `CHANGELOG.md`, and creates the release commit and annotated tag locally ([releasing.md](../releasing.md)).
