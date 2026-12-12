# @papita/web-core

Framework-agnostic browser/edge/Node helpers shared by both frontend profiles (ADR-0008):
API client, typed errors, idempotency, form error mapping, tenant-scoped query keys, i18n,
CSV export safety, display-only ACL checks and design token roles.

- **Zero runtime dependencies.** Only web-standard APIs (`fetch`, `Headers`, `AbortController`,
  `crypto.randomUUID`, `Intl`).
- ESM only; works in browsers, Next.js (server and client), Vite and Node 22+.

```ts
import { createApiClient, withIdempotency, isApiError } from "@papita/web-core";
import "@papita/web-core/tokens.css";
```

## Install

```sh
pnpm add "@papita/web-core@github:Elmorralito/papita-project-framework#vX.Y.Z&path:/packages/ts/web-core"
```

Pin the framework tag; every `@papita/*` package shares one version. `dist` is not
committed: a git install builds it with the package's `prepare` script (`tsc`), and the
tarball ships `src` so source and declaration maps resolve. pnpm may skip dependency build
scripts unless the package is allowed, e.g. `onlyBuiltDependencies: ["@papita/web-core"]` in
`pnpm-workspace.yaml` (or `"pnpm": { "onlyBuiltDependencies": [...] }` in `package.json`).

## API client

```ts
const api = createApiClient({
  baseUrl: "/api",                       // or "https://api.example.com/v1"
  onUnauthorized: () => router.push("/sign-in"),
  headers: () => ({ "Accept-Language": i18n.locale }),
  timeoutMs: 15_000,                     // default 30 000; 0 disables; else 1..2_147_483_647
  // fetch: customFetch,                 // default globalThis.fetch
});

const item = await api.get<Item>(apiPath`/items/${id}`, { query: { expand: "owner" } });
```

| Behaviour | Detail |
| --- | --- |
| Credentials | Always `credentials: "same-origin"`. |
| CSRF signal | Always sends `X-Requested-With: XMLHttpRequest`; callers cannot override it. |
| Unsafe methods | `post`/`put`/`patch`/`delete` (and `download` with `method: "POST"`) **require** `idempotencyKey`. It is never generated implicitly, because a key minted per attempt defeats replay protection. |
| Paths | Must be relative to `baseUrl`; absolute URLs, `//host`, backslashes and `.`/`..` segments throw. Use the `apiPath` tag to encode interpolated segments. |
| Bodies | Plain values are sent as JSON with `Content-Type: application/json` (a caller value is replaced). `FormData`, `Blob`, `URLSearchParams` and binary buffers are sent as-is and keep a caller `Content-Type` (e.g. `application/octet-stream`), except `FormData`, whose multipart boundary fetch generates. Bodyless requests never send `Content-Type`. |
| Timeouts / aborts | `timeoutMs` (client or per request) must be `0` (disabled) or 1..2 147 483 647 ms; anything else throws `RangeError` (at creation for the client option). Timeouts throw `ApiError` `TIMEOUT` (status 0); network failures throw `NETWORK_ERROR`; a caller's `AbortSignal` rethrows its own abort reason. |
| 401 | `onUnauthorized(error)` runs once, then the `ApiError` is thrown (a throwing handler cannot mask it). |

### Idempotent submits

Create **one key per logical submit** and reuse it for every retry, so a retry after a lost
response replays the original write instead of repeating it:

```ts
await withIdempotency((idempotencyKey) => api.post("/orders", draft, { idempotencyKey }), {
  retries: 2,              // default
  // key: persistedKey,    // reuse a key across page reloads
  // signal: controller.signal,
});
```

Retries happen only for `isRetryableError` failures (network/timeout, 408, 429, 5xx except 501,
`IDEMPOTENCY_IN_PROGRESS`), with exponential backoff that honours `Retry-After`.

### Downloads

```ts
const { blob, filename } = await api.download("/reports/42/export", { fallbackFilename: "report.csv" });
```

`filename` comes from `Content-Disposition` (`filename*` preferred) and is reduced to a bare,
safe file name: paths, control characters, bidi overrides and leading dots are stripped.

## Errors

Every failure is an `ApiError { status, errorCode, message, details, correlationId, retryAfterSeconds }`
built from the platform envelope (ADR-0005):

```json
{ "error": { "error_code": "CONFLICT", "message": "…", "details": {}, "correlation_id": "…" } }
```

- Only envelope fields are trusted. Anything else (HTML error pages, plain text, malformed
  envelopes) becomes `HTTP_<status>` with a generic message; **raw bodies are never echoed**.
- Error codes, correlation ids and message length are validated; invalid values are dropped.
- Legacy `{"detail": [...]}` validation lists are reduced to `{ errors: [{ loc, msg, type }] }`
  (input values are discarded).
- `isApiError(value)` also recognises instances from a duplicated copy of the package.
- `parseRetryAfter` accepts delta-seconds or an HTTP-date; negative or malformed values yield `null`.

## Forms

`mapServerErrors(errorOrDetails, { fieldMap?, allowNested? })` returns
`{ fields, entries, formErrors }`; pass `entries` to react-hook-form's `setError(name, { message })`.
`locToPath(["body", "items", 0, "name"])` gives `"items.0.name"`; prototype-polluting segments are rejected.

## Query keys

```ts
const keys = createQueryKeys({ tenantId: "tenant-a", principalId: session.userId });
const items = keys.resource("items");
items.all;               // ["tenant-a", "<user>", "items"]
items.list({ page: 2 }); // ["tenant-a", "<user>", "items", "list", { page: 2 }]
items.detail(id);        // ["tenant-a", "<user>", "items", "detail", id]
queryClient.invalidateQueries({ queryKey: keys.all }); // everything for this user
```

Every key starts with `[tenantId, principalId]`, so a shared cache can never serve one user's
data to another after a sign-out or tenant switch. List params are key-sorted and frozen;
a `__proto__` param key throws a `TypeError`, since key hashers such as TanStack Query's
would silently drop it and merge distinct cache entries. Params built from a URL
(`Object.fromEntries(searchParams)`) must be filtered to the keys the page expects first, or a
crafted link throws during render.

## i18n

```ts
const en = { common: { save: "Save" }, greeting: "Hello, {name}", items: { "=0": "No items", one: "{count} item", other: "{count} items" } };
const i18n = createI18n<typeof en>({ "en-US": en, "es-ES": es }, { fallback: "en-US", detect: browserLanguages });

i18n.t("common.save");               // keys are typed dotted paths
i18n.t("greeting", { name: "Ada" }); // {name} interpolation (output is text, not HTML)
i18n.plural("items", 3);             // =N, then Intl.PluralRules category, then "other"
i18n.registerLocale("fr-FR", fr, { label: "Français" });
i18n.forLocale(request.headers.get("Accept-Language") ?? "").t("common.save"); // per-request on the server
negotiateLocale("es-419,en;q=0.8", ["en-US", "es"], "en-US"); // "es"
```

Non-fallback catalogs may be partial (`DeepPartialCatalog<C>`); missing keys fall back to the
fallback catalog, then to the key itself (reported through `onMissingKey`). Text direction is
derived for RTL languages.

## CSV

`safeCsvCell(value)` neutralises formula injection by prefixing `'` to text starting with
`=`, `+`, `-`, `@`, TAB or CR (real numbers stay numeric), then quotes per RFC 4180.
`toCsv(rows, columns, { delimiter, newline, header, bom })` applies it to headers and cells.

## Decimal amounts

Money stays a canonical decimal string (`"1234.5"`) and is computed with `BigInt`, so totals
match the backend's `Decimal` results (`papita.core.money`) instead of drifting with floats.

```ts
const format = numberFormatForLocale("de-DE");          // { decimalSeparator: ",", groupSeparator: "." }
parseDecimal("1.234,5", format);                       // "1234.5"
parseDecimal("1.500", { decimalSeparator: "." });      // "1.500"; separators are never guessed
parsePercent("19 %", format);                           // "19"; null outside [0, 100]

computeLineAmounts({ quantity: "3", unitPrice: "1000", discountPercent: "10", taxPercent: "19" });
// { netUnitPrice: "900.000000", netSubtotal: "2700.00", taxAmount: "513.00", total: "3213.00", ... }
sumDecimals(["0.1", "0.2"]);                            // "0.30"
formatDecimal("3213.00", "de-DE", { style: "currency", currency: "EUR" });
```

- Invalid input returns `null`: grouping in the wrong place, exponents, currency symbols,
  negatives (unless `allowNegative`), more than 64 characters or 12 fraction digits.
- `unitPrice` is the gross price; the net unit price keeps `unitPlaces` (6), money keeps
  `places` (2), tax is charged on the rounded net subtotal, and rounding is half-up.
- Display only: the server recomputes and validates every amount it stores.

## ACL (display only)

`createAcl(grants, { implies })` answers `can("orders.read")` for hiding or disabling UI.
`write` implies `read` by default; `*` and `<resource>.*` are wildcards. `acl.grants`
returns a fresh copy of the expanded set on every read, so mutating it never changes `can()`.
**The server is authoritative**: this never protects data, and the UI must still handle 403
responses.

## Design tokens

`@papita/web-core/tokens.css` defines token **roles** (`--papita-ground`, `--papita-surface`,
`--papita-ink`, `--papita-accent`, `--papita-ok|warn|block|info`, `--papita-focus`, spacing,
radii, shadows, target sizes, type, motion) with neutral light/dark defaults. Durations drop to
`0ms` under `prefers-reduced-motion`. Apps map their own brand onto these roles in a stylesheet
loaded afterwards; no brand values ship here.

## Development

```sh
pnpm --filter @papita/web-core build      # tsc -> dist (consumers import dist; `pnpm install` runs it via prepare)
pnpm --filter @papita/web-core typecheck
pnpm --filter @papita/web-core test
```
