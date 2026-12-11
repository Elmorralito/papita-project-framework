# Frontend platform

There are two profiles, and they share the same TypeScript core. Both live in a pnpm workspace under `packages/ts/`.

| Profile | When to use | Serving | Auth boundary |
|---|---|---|---|
| `next-bff` | Apps with sessions, multi-tenant selection, server-side secrets | Next.js standalone (non-root) | The browser talks only to Next.js; the BFF holds the session token in an httpOnly cookie |
| `vite-spa` | Simpler apps, or apps where the API already sets the cookie | nginx-unprivileged, pinned by digest, strict SPA CSP, same-origin `/api` reverse proxy | API cookie (`HttpOnly`, `Secure`, `SameSite=Lax/Strict`, `Path=/api`) plus backend `CookieCsrfMiddleware` |

## `@papita/web-core` (no runtime dependencies)

- **`createApiClient({ baseUrl, fetch?, onUnauthorized?, headers? })`:**
  - always sends `credentials: "same-origin"` and `X-Requested-With`;
  - sends the caller-supplied `Idempotency-Key` on unsafe methods; the caller generates it **once per logical submit** (`withIdempotency()` / `generateIdempotencyKey()`) and reuses it on retries;
  - parses the error envelope into `ApiError { status, errorCode, message, details, correlationId }`;
  - supports blob downloads with the filename taken from `Content-Disposition`.
- **`mapServerErrors(details)`** turns backend validation `details` into form field errors (react-hook-form compatible).
- **`createQueryKeys(scope)`** builds query keys, scoped by tenant and principal so caches never cross users.
- **`createI18n(catalogs, { fallback, detect })`** provides typed catalogs (`DeepStringRecord`) and a locale registry.
- **`safeCsvCell(value)`** neutralizes cells that start with `= + - @ \t \r`.
- **`tokens.css`** holds the design token *roles* only (`--papita-ground`, `--papita-surface`, `--papita-ink`, `--papita-accent`, `--papita-ok/warn/block`, `--papita-line`, radii, shadows, motion). Brand values come from each app's `DESIGN.md` via Impeccable (installed at the framework's pinned standard version with `papita agents install impeccable`; see the `design` component guide and the `ui-heuristics` skill in [agents.md](agents.md#impeccable-alignment)).

## `@papita/next-bff` (peer dependency: `next >=16`)

**`createBffProxy({ upstreamOrigin, upstreamPrefix: "/api/v1", allowPrefixes?, maxBodyBytes: 1_048_576, sessionCookie })`** is hardened against the usual BFF proxy defects (path traversal, dropped query keys, rewritten statuses, broken binary bodies):

- rejects `.`, `..`, empty segments and segments containing `/`, `\` or `%2f`; encodes each segment; asserts that the final pathname starts with `upstreamPrefix`;
- preserves repeated query keys;
- forwards the upstream status (including 201, 202 and 204) and the safe response headers (`Content-Type`, `Content-Disposition`, `ETag`, `Retry-After`, `X-Correlation-ID`);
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

## `@papita/ui` (peer dependency: `react >=19`)

- Accessible primitives built on the token roles: `Button` (variants), `IconButton`, `Input`, `FormField` (automatic label/id/description wiring), `Dialog` (focus trap, Esc to close, focus restore, scroll lock), `StatusNotice` (live region), `ErrorPanel` (shows the correlation id), `FocusAlert`, `ErrorBoundary` fallback.
- No Tailwind dependency: classes are prefixed `papita-` and styles come from `ui.css`, which reads `tokens.css`. Apps may layer Tailwind or shadcn on top.

## `browser-cli-bridge` (opt-in; highest risk)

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
- **Type safety:** `openapi-typescript` generates `src/types/api.d.ts`, and CI fails on drift (the `typegen-check` script).
