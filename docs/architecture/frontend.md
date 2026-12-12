# Frontend platform

There are two profiles, and they share the same TypeScript core. Both live in a pnpm workspace under `packages/ts/`.

Apps install the packages from a framework git tag (`pnpm add "@papita/<pkg>@github:Elmorralito/papita-project-framework#vX.Y.Z&path:/packages/ts/<pkg>"`), all from the same tag. `dist` is not committed, so each package builds it in a `prepare` script (`tsc`) and ships `src` for its source and declaration maps; pnpm may need the packages listed in `onlyBuiltDependencies` to run that script. `@papita/ui` declares `@papita/web-core` as a peer dependency, so apps install both. Every package requires Node.js 22+.

| Profile | When to use | Serving | Auth boundary |
|---|---|---|---|
| `next-bff` | Apps with sessions, multi-tenant selection, server-side secrets | Next.js standalone (non-root) | The browser talks only to Next.js; the BFF holds the session token in an httpOnly cookie |
| `vite-spa` | Simpler apps, or apps where the API already sets the cookie | nginx-unprivileged, pinned by digest, strict SPA CSP, same-origin `/api` reverse proxy | API cookie (`HttpOnly`, `Secure`, `SameSite=Lax/Strict`, `Path=/api`) plus backend `CookieCsrfMiddleware` |

## `@papita/web-core` (no runtime dependencies)

- **`createApiClient({ baseUrl, fetch?, onUnauthorized?, headers?, timeoutMs? })`:**
  - always sends `credentials: "same-origin"` and `X-Requested-With`;
  - sends the caller-supplied `Idempotency-Key` on unsafe methods; the caller generates it **once per logical submit** (`withIdempotency()` / `generateIdempotencyKey()`) and reuses it on retries;
  - times out after `timeoutMs` (default 30 000; `0` disables; otherwise 1 to 2 147 483 647, validated when the client is created and per request) with `ApiError` `TIMEOUT`;
  - sends JSON bodies as `application/json`, and keeps a caller `Content-Type` only for raw (`Blob`, buffer, `URLSearchParams`) bodies;
  - parses the error envelope into `ApiError { status, errorCode, message, details, correlationId }`;
  - supports blob downloads with the filename taken from `Content-Disposition`.
- **`mapServerErrors(details)`** turns backend validation `details` into form field errors (react-hook-form compatible).
- **`createQueryKeys(scope)`** builds query keys, scoped by tenant and principal so caches never cross users.
- **`createI18n(catalogs, { fallback, detect })`** provides typed catalogs (`DeepStringRecord`) and a locale registry.
- **`safeCsvCell(value)`** neutralizes cells that start with `= + - @ \t \r`.
- **Decimal amounts:** `parseDecimal(raw, { decimalSeparator, groupSeparator })` and `parsePercent` read typed numbers under an explicit format (`numberFormatForLocale(locale)` derives it), never guessing separators; `computeLineAmounts`, `sumDecimals`, `roundDecimal` and `formatDecimal` do exact `BigInt` math on decimal strings with the same rounding as `papita.core.money`.
- **`tokens.css`** holds the design token *roles* only (`--papita-ground`, `--papita-surface`, `--papita-ink`, `--papita-accent`, `--papita-ok/warn/block`, `--papita-line`, radii, shadows, motion). Brand values come from each app's `DESIGN.md` via Impeccable (installed at the framework's pinned standard version with `papita agents install impeccable`; see the `design` component guide and the `ui-heuristics` skill in [agents.md](agents.md#impeccable-alignment)).

## `@papita/next-bff` (peer dependency: `next >=16`)

**`createBffProxy({ upstreamOrigin, upstreamPrefix: "/api/v1", allowPrefixes?, mountPath?, maxBodyBytes: 1_048_576, timeoutMs: 30_000, sessionCookie })`** is hardened against the usual BFF proxy defects (path traversal, dropped query keys, rewritten statuses, broken binary bodies):

- rejects `.`, `..`, empty segments and segments containing `/`, `\` or `%2f` at any decoding depth (segments still encoded after four further decodes are rejected); encodes each segment; asserts that the final pathname starts with `upstreamPrefix`;
- preserves repeated query keys;
- forwards the upstream status (including 201, 202 and 204) and the safe response headers (`Content-Type`, `Content-Disposition`, `ETag`, `Retry-After`, `X-Correlation-ID`, `Cache-Control`, `Vary`, a relative `Location`);
- forwards `Cache-Control` (default `no-store`, also when blank); for session-authenticated responses it strips `public` / `s-maxage` / `proxy-revalidate`, removes field-scoped `private="..."` and forces `private` unless `no-store` is set (quoted field lists are parsed as one directive; an unterminated quote becomes `no-store`);
- adds `Cookie` to `Vary` on every response, including anonymous ones when sessions are optional;
- rewrites an upstream `Location` under `upstreamPrefix` onto `mountPath`, and drops it when `mountPath` is not set;
- answers `504 UPSTREAM_TIMEOUT` after `timeoutMs` (1 to 2 147 483 647, validated at creation), `502 UPSTREAM_UNAVAILABLE` on connection errors, and `499 CLIENT_CLOSED` when the browser disconnects first;
- streams binary bodies;
- counts the body limit in bytes;
- requires `application/json` (or an allow-listed content type) and same-origin signals on unsafe methods (CSRF);
- never generates a server-side idempotency key, and rejects unsafe methods that arrive without one.

Session cookie and redirect helpers:

- `setSessionCookie` / `clearSessionCookie` use the `__Host-` prefix, `Secure` by default (off only when `NODE_ENV !== "production"` **and** `PAPITA_INSECURE_COOKIES=1`), `SameSite=Strict`, and a clamped max-age.
- `isTrustedSameOrigin(request)` checks `Sec-Fetch-Site`, then Origin, then Referer.
- `safeRedirectPath(next)` rejects protocol-relative paths, backslashes, control characters and API targets.
- `sealedCookie<T>(name, { secret, previousSecrets?, maxAgeSeconds, guard, encrypt? })` is HMAC-SHA256 (or AES-256-GCM with `encrypt: true`) with constant-time compare, expiry and key rotation; the cookie path is set when writing it. Apps use this single implementation instead of hand-rolled signed cookies.
- `pkce()` returns `{ verifier, challenge }`; `randomToken()` and `timingSafeEqual()` are also provided.

**`createAuthProxy({ publicPaths, loginPath, csp })`** is for Next 16 `proxy.ts`. It:

- creates a per-request nonce and sets a CSP of the form `script-src 'self' 'nonce-…' 'strict-dynamic'` (no `unsafe-eval`, no `unsafe-inline` for scripts);
- returns a JSON 401 for `/api/*` and redirects pages to login with a safe `next` parameter.

**`securityHeaders({ hsts, extraConnectSrc })`** returns the headers for `next.config.ts`.

## `@papita/ui` (peer dependencies: `react >=19`, `@papita/web-core`)

- Accessible primitives built on the token roles: `Button` (variants), `IconButton`, `Input`, `FormField` (automatic label/id/description wiring), `Dialog` (focus trap, Esc to close, focus restore, scroll lock), `StatusNotice` (live region), `ErrorPanel` (shows the correlation id), `FocusAlert`, `ErrorBoundary` fallback.
- Data tables: `DataTable` (column order and visibility from `useTablePreferences`, footer totals, compact and editable variants, focusable scroll region), `NumberCellInput` (text input with `inputMode="decimal"`, Enter to commit, dirty and invalid states), `CalculatedCell`, `TableColumnsMenu` (show, hide and reorder columns) and `TablePagination` / `paginateRows`.
- No Tailwind dependency: classes are prefixed `papita-` and styles come from `ui.css`, which reads `tokens.css`. Apps may layer Tailwind or shadcn on top.

## `@papita/web-data` (data layer; zod and TanStack Query)

- **Zod schemas** matching the platform's wire formats: `errorEnvelopeSchema` (ADR-0005), `pageSchema(item)` for cursor pages (`{ items, next_cursor, meta }`), `pageQuerySchema` (limit 1 to 200, rejects out-of-range values instead of clamping), and `decimalStringSchema` (canonical money strings).
- **`createAppQueryClient()`** sets the retry policy from web-core's `isRetryableError`, a 30-second stale time, no refetch on window focus, and no automatic mutation retries.
- **`idempotentMutation(submit, options)`** gives each logical submit one `Idempotency-Key`, replayed on every retry, with an optional persisted key for page reloads.

## `@papita/openapi-typegen` (types from the spec, with a drift gate)

- `papita-typegen --spec <openapi> --out <file.d.ts>` writes the types; `--check` exits 1 when the committed file is missing or differs from what the spec produces.
- Output is deterministic, and its header names only the spec's file name.
- It pins TypeScript 5.9.3 as its own dependency, because `openapi-typescript` needs the TypeScript 5 compiler API and the workspace's TypeScript 7 native port does not provide it. The rest of the workspace keeps TypeScript 7.

## `browser-cli-bridge` (opt-in; highest risk)

Status: the native host, the policy, consent and the installer are built in `packages/ts/browser-cli-bridge/`. The MV3 extension and its consent popup are planned. See [ADR-0014](../adr/0014-browser-cli-bridge.md) and the package README.

An MV3 extension plus a stdlib-only native host. Hardening:

- the origin is derived from `sender.origin` / `sender.tab.url`, never from the message, and `sender.id` is checked;
- exact origin and port allowlist;
- per-origin consent with expiry;
- the prompt is passed after `--`, and the model name must match a regex;
- the environment is **allowlisted**, not denylisted;
- per-origin rate limit;
- the CLIs run in non-agentic, no-tools mode where the CLI supports it; for CLIs that cannot disable tools, a confirmation is required per request;
- output cap and timeout.

## Testing

- **Unit and component tests:** Vitest + Testing Library in every package.
- **App templates:** Playwright smoke tests, axe WCAG 2.2 AA checks, and Lighthouse CI as an optional step.
- **Type safety:** `papita-typegen` (`@papita/openapi-typegen`) generates `src/types/api.d.ts` from the committed spec. Run it with `--check` in a `typegen:check` script and add that script to the Node quality workflow's `scripts` input, so CI fails on drift.
