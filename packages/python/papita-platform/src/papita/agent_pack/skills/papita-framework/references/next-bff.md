# `@papita/next-bff`

`pnpm add "@papita/next-bff@github:Elmorralito/papita-project-framework#vX.Y.Z&path:/packages/ts/next-bff"`
(pin the framework tag). Optional peer dependency: `next >=16`.

Hardened backend-for-frontend building blocks for Next.js 16 apps in front of a
token-authenticated API: a catch-all proxy that turns the session cookie into
`Authorization: Bearer`, session cookie helpers, CSRF origin checks, safe redirects, sealed
cookies for OAuth/OIDC state, PKCE, a `proxy.ts` auth gate with a per-request CSP nonce, and
static security headers. Only web-standard APIs (`Request`, `Response`, `Headers`, `URL`,
`fetch`, Web Crypto), no `node:` imports, so the same code runs on the Node.js and Edge runtimes.

## Use it for

- `app/api/proxy/[...path]/route.ts`: the only path from the browser to the API.
- `proxy.ts`: session gate (JSON 401 for `/api/*`, login redirect for pages) and nonce CSP.
- Login, logout and OIDC callback route handlers (cookies, CSRF check, safe `?next=`).
- `next.config.ts` static headers.

## Quick start

```ts
// app/api/proxy/[...path]/route.ts
import { createBffRouteHandlers } from "@papita/next-bff";

export const { GET, HEAD, POST, PUT, PATCH, DELETE } = createBffRouteHandlers({
  upstreamOrigin: process.env.UPSTREAM_API_ORIGIN!, // server-only, e.g. http://api.example.internal:8000
  upstreamPrefix: "/api/v1",
  allowPrefixes: ["/items", "/reports"],
  mountPath: "/api/proxy",
});
```

```ts
// proxy.ts
import { NextResponse, type NextRequest } from "next/server";
import { createAuthProxy } from "@papita/next-bff";

const authProxy = createAuthProxy({
  loginPath: "/login",
  publicPaths: ["/api/auth/login", "/api/auth/callback"],
  csp: { developmentEval: true }, // 'unsafe-eval' only when NODE_ENV === "development"
});

export function proxy(request: NextRequest) {
  return authProxy(request, ({ requestHeaders }) => NextResponse.next({ request: { headers: requestHeaders } }));
}
```

```ts
// app/api/auth/login/route.ts
import { isTrustedSameOrigin, safeRedirectPath, setSessionCookie } from "@papita/next-bff";

export async function POST(request: Request) {
  if (!isTrustedSameOrigin(request)) return new Response(null, { status: 403 });
  const { token, expiresIn, next } = await exchangeCredentials(request); // your upstream call
  const headers = new Headers({ "Cache-Control": "no-store" });
  setSessionCookie(headers, token, { maxAgeSeconds: expiresIn });
  return Response.json({ next: safeRedirectPath(next) }, { headers });
}
```

Browser code uses `@papita/web-core` with `createApiClient({ baseUrl: "/api/proxy" })`.

## Key APIs

| Name | Purpose |
|---|---|
| `createBffRouteHandlers(options)` / `createBffProxy(options)` | Next 16 route handlers `{ GET, HEAD, POST, PUT, PATCH, DELETE }` / bare `(request, params) => Promise<Response>` |
| `BffProxyOptions` | `upstreamOrigin` (required, bare origin), `upstreamPrefix="/api/v1"`, `allowPrefixes`, `mountPath`, `maxBodyBytes=1_048_576`, `timeoutMs=30000`, `sessionCookie`, `requireSession=true`, `requireIdempotencyKey=true`, `allowedContentTypes=["application/json"]`, `trustedOrigins`, `clearSessionOnUpstream401=false`, `responseCsp`, `fetch` |
| `createAuthProxy({ publicPaths, loginPath, sessionCookieName?, csp?, apiPrefix="/api", publicOrigin? })` | `proxy.ts` gate; `next` callback receives `{ requestHeaders, nonce, csp }` with `x-nonce` set |
| `decideAuth`, `isPublicPath`, `isApiPath`, `prepareCspRequest` | Pieces of the gate for custom proxies |
| `buildCsp(nonce, opts)`, `generateNonce`, `assertCspSources` | Nonce + `'strict-dynamic'` CSP; `CspOptions`: `extraConnectSrc`, `extraImgSrc`, `extraFontSrc`, `extraStyleSrc`, `allowInlineStyleAttributes`, `upgradeInsecureRequests`, `reportTo`, `developmentEval` |
| `securityHeaders({ hsts=true, hstsPreload=false, extraConnectSrc, baselineCsp=true })` | `HeaderEntry[]` for `next.config.ts` `headers()` |
| `setSessionCookie(headers, token, { name?, maxAgeSeconds?, secure? })`, `clearSessionCookie`, `readSessionToken` | `__Host-session`, `HttpOnly`, `Secure`, `SameSite=Strict`, max-age clamped to `SESSION_MAX_AGE_BOUNDS` (60 s to 7 days) |
| `readCookie`, `parseCookieHeader`, `serializeCookie`, `clampMaxAge` | Low-level cookie helpers |
| `isTrustedSameOrigin(request, { trustedOrigins? })`, `checkTrustedSameOrigin`, `normalizeOrigins` | CSRF check: `Sec-Fetch-Site`, then `Origin`, then `Referer` |
| `safeRedirectPath(next, { fallback="/", disallowPrefixes=["/api"] })` | Same-site relative destinations only |
| `sealedCookie<T>(name, { secret, previousSecrets?, maxAgeSeconds, guard, encrypt? })` | `seal`, `unseal`, `read(request)`, `setCookie(headers, value, attrs?)`, `clearCookie`; HMAC-SHA256 or AES-256-GCM, bound to the cookie name |
| `pkce()`, `pkceChallenge`, `randomToken(bytes=32)`, `timingSafeEqual` | OIDC helpers; `pkce()` → `{ verifier, challenge, method: "S256" }` |
| `errorResponse`, `resolveCorrelationId`, `NONCE_HEADER`, `DEFAULT_SESSION_COOKIE`, `isSafeMethod` | Envelope responses and constants |

## Invariants

- The browser never holds API tokens: the token lives only in the session cookie and the proxy
  turns it into the bearer header. Never return tokens in JSON or expose `upstreamOrigin` with
  a `NEXT_PUBLIC_` prefix.
- Browser-to-API traffic goes only through `createBffRouteHandlers`, with `allowPrefixes`
  listing the upstream areas the UI needs; no hand-written forwarding route handlers.
- Keep `requireSession`, `requireIdempotencyKey` and the CSRF check on. The BFF never
  generates idempotency keys; the browser sends one per logical submit.
- Custom state-changing handlers (login, logout, callback) call `isTrustedSameOrigin` first;
  every user-supplied redirect target goes through `safeRedirectPath`.
- The CSP comes from `createAuthProxy`: nonce plus `'strict-dynamic'`, never `'unsafe-inline'`
  or `'unsafe-eval'` in `script-src`. Keep `securityHeaders` `extraConnectSrc` in sync.
- OAuth/OIDC state and the PKCE verifier live in a `sealedCookie` with a secret of at least
  32 bytes from server env; compare `state` with `timingSafeEqual`. No hand-rolled signed cookies.
- `createAuthProxy` checks cookie presence only; the upstream API validates the token.

## Extension points

- Proxy: `allowedContentTypes` and `maxBodyBytes` (uploads), `trustedOrigins` (behind a
  reverse proxy), `clearSessionOnUpstream401`, `responseCsp`, `fetch` (tests).
- Gate: `csp` options or `false`, `apiPrefix`, `publicOrigin` for absolute login redirects;
  compose `decideAuth` + `prepareCspRequest` for a custom gate.
- Sealed cookies: `previousSecrets` for rotation, `encrypt: true` for confidential payloads.

## Verify

```bash
pnpm --filter @papita/next-bff build
pnpm --filter @papita/next-bff typecheck
pnpm --filter @papita/next-bff test
# in the app: call the route handlers with a Request and an injected `fetch`; expect 403 without
# a same-origin signal, 400 without Idempotency-Key, 404 for `..` or `%2f` segments
```

## Common mistakes

- Creating the handlers at module load when `UPSTREAM_API_ORIGIN` is missing during
  `next build` (the origin is validated at creation); provide it or create the proxy lazily.
- Statically prerendering pages that need the nonce; nonce CSP requires dynamic rendering.
- Leaving login or callback routes out of `publicPaths`, causing a 401/redirect loop.
- Redirecting to a raw `?next=` value.
- Setting `PAPITA_INSECURE_COOKIES=1` anywhere except plain-HTTP local development.
- Reading the session token in client components; it is `HttpOnly` by design.
