# `@papita/web-core`

`pnpm add "@papita/web-core@github:Elmorralito/papita-project-framework#vX.Y.Z&path:/packages/ts/web-core"`
(pin the framework tag; every `@papita/*` package shares one version). Zero runtime
dependencies, ESM only, Node.js 22+. `dist` is not committed: a git install builds it with the
package's `prepare` script (`tsc`), so pnpm may need it allowed to run build scripts
(`onlyBuiltDependencies: ["@papita/web-core"]` in `pnpm-workspace.yaml`, or
`pnpm.onlyBuiltDependencies` in `package.json`).

The framework-agnostic core that both frontend profiles share. It runs in browsers, Next.js
(server and client), Vite and Node using only web-standard APIs (`fetch`, `Headers`,
`AbortController`, `crypto.randomUUID`, `Intl`). It provides the API client for the platform
error envelope, the typed `ApiError`, idempotent submits, tenant-scoped query keys, form error
mapping, typed i18n, formula-safe CSV, display-only ACL checks and the design token roles.

## Use it for

- Every request from the browser to the API (Vite profile) or to the BFF proxy (Next profile).
- Retrying writes safely with one idempotency key per logical submit.
- Mapping server validation errors onto form fields and showing user-safe error messages.
- Query keys that can never serve one user's cached data to another.
- Typed translation catalogs, CSV exports, downloads, and theming through `--papita-*` roles.

## Quick start

```ts
import "@papita/web-core/tokens.css";
import { apiPath, createApiClient, createQueryKeys, isApiError, mapServerErrors, withIdempotency } from "@papita/web-core";

export const api = createApiClient({
  baseUrl: "/api/v1", // Next BFF profile: "/api/proxy"
  onUnauthorized: () => window.location.assign("/login"),
  headers: () => ({ "Accept-Language": i18n.locale }),
  timeoutMs: 15_000,
});

const keys = createQueryKeys({ tenantId: session.tenantId, principalId: session.userId });
export const itemKeys = keys.resource("items");

export const getItem = (id: string) => api.get<Item>(apiPath`/items/${id}`);
// useQuery({ queryKey: itemKeys.detail(id), queryFn: () => getItem(id) })

export async function submitItem(draft: ItemDraft, setError: (name: string, e: { message: string }) => void) {
  try {
    return await withIdempotency((idempotencyKey) => api.post<Item>("/items", draft, { idempotencyKey }));
  } catch (error) {
    if (!isApiError(error) || error.status !== 422) throw error;
    for (const { name, message } of mapServerErrors(error).entries) setError(name, { message });
    return null;
  }
}
```

## Key APIs

| Name | Purpose |
|---|---|
| `createApiClient({ baseUrl, fetch?, refreshSession?, onUnauthorized?, headers?, timeoutMs=30000 })` | `get(path, opts?)`, `post\|put\|patch(path, body, { idempotencyKey, query?, headers?, signal?, timeoutMs?, skipAuthRefresh? })`, `delete(path, { idempotencyKey, body? })`, `download(path, { fallbackFilename?, method? })` → `{ blob, filename, contentType }`, `stream(path, { method?, body?, idempotencyKey?, accept? })` → `Response` (connect timeout clears once headers arrive). `refreshSession` deduplicates concurrent 401 refreshes and retries once with the same `idempotencyKey` before `onUnauthorized`. Always `credentials: "same-origin"` and `X-Requested-With: XMLHttpRequest`. `timeoutMs`: `0` disables, else 1..2147483647 (`RangeError` otherwise). JSON bodies get `application/json`; raw `Blob`/buffer/`URLSearchParams` bodies keep a caller `Content-Type`; `FormData` and bodyless requests never carry one |
| `` apiPath`/items/${id}` `` | Percent-encodes each interpolated value as one path segment |
| `withIdempotency(fn, { key?, retries=2, shouldRetry?, retryDelayMs?, signal? })` | Runs `fn(idempotencyKey, attempt)` with one key reused on every retry; backoff honours `Retry-After` |
| `generateIdempotencyKey`, `isValidIdempotencyKey`, `isRetryableError` | Key helpers; retryable = network/timeout, 408, 429, 5xx except 501, `IDEMPOTENCY_IN_PROGRESS` |
| `ApiError { status, errorCode, message, details, correlationId, retryAfterSeconds }`, `isApiError` | Typed failure from the envelope; `status: 0` with `NETWORK_ERROR` / `TIMEOUT` for transport errors |
| `apiErrorFromResponse`, `apiErrorFromBody`, `parseRetryAfter`, `genericErrorMessage` | Envelope parsing for custom transports; non-envelope bodies become `HTTP_<status>` |
| `mapServerErrors(source, { fieldMap?, allowNested? })`, `locToPath` | `{ fields, entries, formErrors }` for react-hook-form `setError` |
| `createQueryKeys({ tenantId, principalId })` | `.all`, `.resource(name).{all, lists(), list(params), details(), detail(id)}`, `.key(...parts)`; every key starts `[tenantId, principalId]`; a `__proto__` list-param key throws `TypeError` (filter URL-derived params to known keys first) |
| `createI18n(catalogs, { fallback, detect?, onMissingKey? })` | `t`, `plural`, `setLocale`, `registerLocale`, `forLocale` (per request), `subscribe`; plus `negotiateLocale`, `browserLanguages`, `canonicalLocale` |
| `toCsv(rows, columns, { delimiter, newline, header, bom })`, `safeCsvCell(value, delimiter?)` | RFC 4180 CSV with formula-injection neutralisation |
| `createAcl(grants, { implies })` | `can`, `canAny`, `canAll` for hiding or disabling UI only; `grants` returns a fresh copy of the expanded set |
| `filenameFromContentDisposition`, `sanitizeFilename` | Bare, safe download filenames |
| `IDEMPOTENCY_HEADER`, `CORRELATION_HEADER`, `REQUESTED_WITH_HEADER`, `IDEMPOTENCY_KEY_PATTERN`, `CORRELATION_ID_PATTERN` | Wire constants shared with the backend |
| `@papita/web-core/tokens.css` | Token roles (`--papita-ground`, `--papita-surface`, `--papita-ink`, `--papita-accent`, `--papita-ok\|warn\|block\|info`, `--papita-focus`, spacing, radii, type, motion) with light/dark defaults |

## Invariants

- The browser never holds API tokens: no `Authorization` header from browser code and nothing
  in `localStorage`/`sessionStorage`. Auth is the same-origin cookie (API cookie in the Vite
  profile, BFF session in the Next profile).
- All requests go through `createApiClient`; paths stay relative to `baseUrl` and
  interpolated segments go through `apiPath`. No hand-rolled `fetch` wrappers.
- Every unsafe call passes an `idempotencyKey` created once per logical submit
  (`withIdempotency`, or a key persisted across reloads); never mint a key per attempt.
- Users see `ApiError.message` (user-safe by contract) or a generic message, never raw bodies,
  `details`, `cause` or a plain `Error.message`. Log or display `correlationId` for support.
- Query keys come from `createQueryKeys`; on sign-out or tenant switch invalidate `keys.all`
  or clear the cache.
- `createAcl` is display-only: the server authorizes and the UI still handles 403.
- Exports go through `toCsv`/`safeCsvCell`; `t()` output is text, never injected as HTML.
- Brand values override `--papita-*` roles in an app stylesheet loaded after `tokens.css`.

## Extension points

- `fetch` (inject for tests or server rendering), `headers` (function evaluated per request),
  `onUnauthorized` (runs once per 401, before the error is thrown).
- `withIdempotency`: `key`, `shouldRetry`, `retryDelayMs`, `signal`.
- `mapServerErrors` `fieldMap`; `createI18n` `registerLocale`, `detect`, `onMissingKey`;
  `createAcl` `implies` (default `{ write: ["read"] }`); `keys.key(...)` for other key shapes.

## Verify

```bash
pnpm --filter @papita/web-core build      # consumers and @papita/ui import dist (prepare runs it on install)
pnpm --filter @papita/web-core typecheck
pnpm --filter @papita/web-core test
# in the app: inject `fetch` into createApiClient and assert Idempotency-Key on every unsafe call
```

## Common mistakes

- Calling `generateIdempotencyKey()` inside a retry loop, which turns a replay into a duplicate.
- Passing absolute URLs, `//host` or `..` segments to client methods (they throw `TypeError`).
- Sending binary uploads without a `Content-Type` header (the BFF answers `415`); pass it in
  `headers` together with the raw body.
- `error instanceof ApiError` across bundles; use `isApiError`.
- Hand-built query key arrays without the tenant/principal prefix.
- Rendering `String(error)` or `error.details` to users.
- Putting secrets in `VITE_*` / `NEXT_PUBLIC_*` values or in the `headers` option.
