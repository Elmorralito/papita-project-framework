# @papita/next-bff

Hardened backend-for-frontend (BFF) building blocks for Next.js 16 apps that sit
in front of a token-authenticated HTTP API:

- **`createBffProxy` / `createBffRouteHandlers`**: a catch-all route handler that
  forwards browser calls to a server-only upstream. It turns the session cookie
  into `Authorization: Bearer <token>`.
- **Session cookies**: `__Host-` prefix, `HttpOnly`, `SameSite=Strict`, `Secure`.
- **CSRF**: `isTrustedSameOrigin` (Sec-Fetch-Site, then Origin, then Referer).
- **Safe redirects**: `safeRedirectPath` for `?next=` destinations.
- **Sealed cookies**: tamper-proof, expiring payloads (HMAC-SHA256 or AES-256-GCM)
  for OAuth/OIDC transaction state.
- **PKCE and tokens**: `pkce()`, `randomToken()`, `timingSafeEqual()`.
- **CSP and auth gate**: `createAuthProxy` for `proxy.ts` (per-request nonce,
  `'strict-dynamic'`, JSON 401 for APIs, login redirects for pages).
- **Static headers**: `securityHeaders()` for `next.config.ts`.

Everything uses web-standard `Request`, `Response`, `Headers`, `URL`, `fetch`,
`ReadableStream` and Web Crypto. There are no `node:` imports and no runtime
dependency on `next`, so the same code runs on the Node.js and Edge runtimes.
`next` is an optional peer dependency.

## Install

```sh
pnpm add "@papita/next-bff@github:Elmorralito/papita-project-framework#vX.Y.Z&path:/packages/ts/next-bff"
```

Pin the framework tag; every `@papita/*` package shares one version. `dist` is not
committed: a git install builds it with the package's `prepare` script (`tsc`), and the
tarball ships `src` so source and declaration maps resolve. pnpm may skip dependency build
scripts unless the package is allowed, e.g. `onlyBuiltDependencies: ["@papita/next-bff"]` in
`pnpm-workspace.yaml` (or `"pnpm": { "onlyBuiltDependencies": [...] }` in `package.json`).
Requires Node.js 22+.

## 1. Proxy route: `app/api/proxy/[...path]/route.ts`

```ts
import { createBffRouteHandlers } from "@papita/next-bff";

export const { GET, HEAD, POST, PUT, PATCH, DELETE } = createBffRouteHandlers({
  // Server-only. Never expose it with a NEXT_PUBLIC_ prefix.
  upstreamOrigin: process.env.UPSTREAM_API_ORIGIN!, // e.g. http://api.example.internal:8000
  upstreamPrefix: "/api/v1", // default
  allowPrefixes: ["/items", "/reports"], // optional, relative to upstreamPrefix
  mountPath: "/api/proxy", // rewrites upstream `Location: /api/v1/...` onto the BFF (dropped when unset)
  maxBodyBytes: 1_048_576, // default 1 MiB, counted in bytes
  timeoutMs: 30_000, // time to upstream response headers; 1..2_147_483_647
  // sessionCookie: "__Host-session",       // default
  // allowedContentTypes: ["application/json"],
  // trustedOrigins: ["https://app.example.com"], // when request.url is an internal address; bare https origins (http only for localhost)
});
```

`createBffProxy(options)` returns the bare `(request, { path }) => Promise<Response>`
handler if you want to wrap it yourself. `createBffRouteHandlers` adapts it to the
Next 16 signature, where `context.params` is a Promise.

The upstream origin and every other option (prefixes, limits, `timeoutMs` between 1 and
2 147 483 647 ms, content types, trusted origins) are validated when the handlers are
created. If the env var is
missing during `next build`, either provide it at build time or create the proxy
lazily inside the handler.

### What the proxy enforces

| Concern | Behaviour |
| --- | --- |
| Path | Each catch-all segment is rejected if it is empty, `.`, `..`, or contains `/`, `\`, control characters, `%2f` / `%5c` (any case) or encoded dot segments. Every further-decoded form is checked too, and a segment that is still percent-encoded after four further decodes is rejected (fail closed). Malformed percent sequences (e.g. a literal `100%`) are rejected. Valid segments are percent-encoded one by one, and the final pathname must stay under `upstreamPrefix` (and `allowPrefixes`). Rejections return `404`. |
| Query | Copied verbatim, so repeated keys and their order survive. |
| Request headers | Only `Accept`, `Accept-Language`, `Content-Type`, `If-Match`, `If-None-Match`, `Idempotency-Key`, `X-Correlation-ID`, plus `Authorization: Bearer <session cookie>`. The browser's `Cookie` and `Authorization` headers are never forwarded. An incoming `X-Correlation-ID` is reused only if it matches the backend pattern (8-128 chars of `A-Z a-z 0-9 . _ -`); otherwise a UUID is minted. |
| Session | No session cookie returns `401` (set `requireSession: false` to forward anonymously). |
| Unsafe methods | `POST`/`PUT`/`PATCH`/`DELETE` need a trusted same-origin signal (otherwise `403`), an allow-listed `Content-Type` when a body is present (otherwise `415`), and a client-supplied `Idempotency-Key` (otherwise `400`). The key is never generated server-side. |
| Body limit | Counted in bytes while streaming (multibyte characters count fully) and checked against `Content-Length` up front. Over the limit returns `413`. |
| Response | Upstream status passes through (`201`, `202`, `204`, `304`, ...). Bodies are streamed untouched, including binary. Only `Content-Type`, `Content-Disposition`, `ETag`, `Retry-After`, `X-Correlation-ID`, `Cache-Control`, `Vary` (with `Cookie` added) and a relative `Location` are kept. `Set-Cookie`, `Server`, CORS and other headers are dropped. Every response gets `X-Content-Type-Options: nosniff` and a sandboxing CSP (`responseCsp`). |
| Caching | `Cache-Control: no-store` is the default, also for a blank upstream value. When a session token was forwarded, `public`, `s-maxage`, `proxy-revalidate` and field-scoped `private="..."` are removed, `private` is added unless `no-store` is present (`max-age`, `no-cache` and friends are kept; quoted field lists stay intact, and a value with an unterminated quote becomes `no-store`). Every response carries the upstream `Vary` plus `Cookie` (also for anonymous requests when `requireSession: false`), so shared caches never serve one user's response, or the anonymous one, to another. |
| Location | Must be a relative path. An upstream `Location` under `upstreamPrefix` is rewritten onto `mountPath`; without `mountPath` it is dropped rather than leaking the internal prefix. |
| Failures | Timeout returns `504 UPSTREAM_TIMEOUT`. Connection errors return `502 UPSTREAM_UNAVAILABLE`. A client that disconnects first gets `499 CLIENT_CLOSED` (non-standard, conventional) and the upstream call is aborted. Upstream error messages and hostnames are never echoed. |

Errors produced by the proxy itself always use this envelope, with
`Cache-Control: no-store`:

```json
{ "error": { "error_code": "IDEMPOTENCY_KEY_REQUIRED", "message": "Idempotency-Key header is required", "details": null, "correlation_id": "..." } }
```

Proxy error codes are `NOT_FOUND`, `INVALID_PATH`, `URI_TOO_LONG`,
`METHOD_NOT_ALLOWED`, `UNAUTHORIZED`, `CSRF_REJECTED`, `UNSUPPORTED_MEDIA_TYPE`,
`IDEMPOTENCY_KEY_REQUIRED`, `INVALID_IDEMPOTENCY_KEY`, `PAYLOAD_TOO_LARGE`,
`INVALID_BODY`, `CLIENT_CLOSED`, `UPSTREAM_TIMEOUT`, `UPSTREAM_UNAVAILABLE` and
`UPSTREAM_INVALID_RESPONSE`.

Browser code calls the BFF like this:

```ts
await fetch("/api/proxy/items", {
  method: "POST",
  headers: { "Content-Type": "application/json", "Idempotency-Key": crypto.randomUUID() },
  body: JSON.stringify({ name: "acme" }),
});
```

## 2. Auth gate and CSP nonce: `proxy.ts`

```ts
import { NextResponse, type NextRequest } from "next/server";
import { createAuthProxy } from "@papita/next-bff";

const authProxy = createAuthProxy({
  loginPath: "/login",
  publicPaths: ["/about", "/api/auth/login", "/api/auth/callback"],
  // publicOrigin: "https://app.example.com", // absolute login redirects behind a reverse proxy (bare https origin, http only for localhost; validated at creation)
  csp: {
    extraConnectSrc: ["https://telemetry.example.com"],
    developmentEval: true, // adds 'unsafe-eval' only when NODE_ENV === "development"
  },
});

export function proxy(request: NextRequest) {
  return authProxy(request, ({ requestHeaders }) =>
    NextResponse.next({ request: { headers: requestHeaders } }),
  );
}

export const config = {
  matcher: [
    {
      source: "/((?!_next/static|_next/image|favicon.ico).*)",
      missing: [{ type: "header", key: "next-router-prefetch" }],
    },
  ],
};
```

For each request, `createAuthProxy`:

- Generates a fresh 128-bit nonce. It sets `x-nonce` and `Content-Security-Policy`
  on the request headers handed to the app (Next.js reads the nonce from the CSP
  header), and the same CSP on the response. A client-supplied `x-nonce` is
  discarded.
- Builds a CSP with `script-src 'self' 'nonce-…' 'strict-dynamic'`,
  `object-src 'none'`, `base-uri 'none'` and `frame-ancestors 'none'`. Scripts
  never get `'unsafe-inline'`, and never get `'unsafe-eval'` outside the dev
  server.
- Without a session cookie, answers `/api/*` with a JSON `401` envelope and
  redirects pages (`307`) to `loginPath?next=<safe path>`.
- Only checks that the session cookie is present. Validating the token is the
  upstream API's job.

Read the nonce in a server component when you render your own `<Script>` tags:

```tsx
import { headers } from "next/headers";
import Script from "next/script";

export default async function RootLayout({ children }: { children: React.ReactNode }) {
  const nonce = (await headers()).get("x-nonce") ?? undefined;
  return (
    <html lang="en">
      <body>
        {children}
        <Script src="/analytics.js" strategy="afterInteractive" nonce={nonce} />
      </body>
    </html>
  );
}
```

Nonce-based CSP requires dynamic rendering. Statically prerendered pages cannot
carry a per-request nonce.

`decideAuth`, `buildCsp`, `generateNonce` and `prepareCspRequest` are exported
for custom gates.

## 3. Static headers: `next.config.ts`

```ts
import type { NextConfig } from "next";
import { securityHeaders } from "@papita/next-bff";

const nextConfig: NextConfig = {
  poweredByHeader: false,
  async headers() {
    return [
      {
        source: "/:path*",
        headers: securityHeaders({
          hsts: true, // default; set false for plain-HTTP local setups
          extraConnectSrc: ["https://telemetry.example.com"], // keep in sync with the proxy CSP
        }),
      },
    ];
  },
};

export default nextConfig;
```

`securityHeaders()` emits `X-Content-Type-Options`, `Referrer-Policy`,
`X-Frame-Options: DENY`, `Permissions-Policy`, `Cross-Origin-Opener-Policy`, HSTS
(`hstsPreload` opt-in), and a baseline CSP. The baseline CSP has no
`script-src`/`style-src`, so it never conflicts with the nonce policy, but it
still covers responses the proxy matcher skips.

## 4. Login, logout and OIDC helpers

```ts
// app/api/auth/login/route.ts
import { isTrustedSameOrigin, safeRedirectPath, setSessionCookie } from "@papita/next-bff";

export async function POST(request: Request) {
  if (!isTrustedSameOrigin(request)) return new Response(null, { status: 403 });
  const { token, expiresIn, next } = await exchangeCredentials(request); // your upstream call
  const headers = new Headers({ "Cache-Control": "no-store" });
  setSessionCookie(headers, token, { maxAgeSeconds: expiresIn }); // clamped to [60 s, 7 days]
  return Response.json({ next: safeRedirectPath(next) }, { headers });
}
```

Use `clearSessionCookie(headers)` to log out, and `readSessionToken(request)` to
read the token on the server.

For OIDC, keep the PKCE verifier and `state` in a sealed cookie:

```ts
import { pkce, randomToken, sealedCookie, timingSafeEqual } from "@papita/next-bff";

const isTxn = (v: unknown): v is { state: string; verifier: string; next: string } =>
  typeof v === "object" && v !== null && typeof (v as { state?: unknown }).state === "string";

const oidcTxn = sealedCookie("__Host-oidc", {
  secret: process.env.OIDC_COOKIE_SECRET!, // >= 32 bytes, e.g. generated with randomToken(32)
  previousSecrets: [], // rotation: old secrets still accepted by unseal
  maxAgeSeconds: 600,
  guard: isTxn,
  encrypt: true, // AES-256-GCM; omit for HMAC-SHA256 signed-only
});

// start
const { verifier, challenge } = await pkce();
const state = randomToken(32);
await oidcTxn.setCookie(headers, { state, verifier, next: "/" }); // SameSite=Lax survives the IdP redirect

// callback
const txn = await oidcTxn.read(request); // null if tampered, expired, malformed or wrong shape
if (txn === null || !timingSafeEqual(txn.state, url.searchParams.get("state") ?? "")) { /* reject */ }
oidcTxn.clearCookie(headers);
```

Sealed values are bound to the cookie name through HKDF, so a value sealed for
one cookie never validates as another.

## Cookie security switch

Cookies are `Secure` with the `__Host-session` name by default. For plain-HTTP
local development only, set both:

```sh
NODE_ENV=development PAPITA_INSECURE_COOKIES=1
```

That switches the default name to `session` and drops `Secure`. The switch is
ignored when `NODE_ENV=production` or when `process` is unavailable (Edge).
Explicit `__Host-` / `__Secure-` names always stay `Secure`. Writers and readers share
`defaultSessionCookieName()`, so `setSessionCookie(headers, token, { secure: true })`
under the switch still writes `session` (with `Secure`), which the proxy and gate read.

## Development

```sh
pnpm build      # tsc -> dist
pnpm typecheck  # src + test
pnpm test       # vitest (injected fake fetch, no network)
```
