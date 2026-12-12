import { defaultSessionCookieName, readCookie } from "./cookies.js";
import { NONCE_HEADER } from "./constants.js";
import { buildCsp, generateNonce, type CspOptions } from "./csp.js";
import { errorResponse, resolveCorrelationId } from "./envelope.js";
import { normalizeOrigins } from "./origin.js";
import { safeRedirectPath } from "./redirect.js";

export type AuthDecision =
  | { action: "continue" }
  | { action: "unauthorized" }
  | { action: "redirect"; location: string };

export interface DecideAuthInput {
  pathname: string;
  search: string;
  hasSession: boolean;
  publicPaths: readonly string[];
  loginPath: string;
  /** Paths answered with a JSON 401 instead of a redirect. Default `/api`. */
  apiPrefix?: string;
}

/** Always reachable without a session (hashed build assets and the image optimizer). */
const BUILT_IN_PUBLIC = ["/_next/static", "/_next/image", "/favicon.ico"];

function matchesPrefix(pathname: string, prefix: string): boolean {
  const p = prefix.replace(/\/+$/, "");
  return p === "" ? pathname === "/" : pathname === p || pathname.startsWith(`${p}/`);
}

/** Raw and decoded pathname; `null` when decoding fails or reveals traversal/backslashes. */
function pathForms(pathname: string): string[] | null {
  let decoded: string;
  try {
    decoded = decodeURIComponent(pathname);
  } catch {
    return null;
  }
  if (decoded.includes("\\") || /(?:^|\/)\.\.?(?:\/|$)/.test(decoded) || decoded.includes("//")) return null;
  return decoded === pathname ? [pathname] : [pathname, decoded];
}

export function isPublicPath(pathname: string, publicPaths: readonly string[], loginPath: string): boolean {
  const forms = pathForms(pathname);
  if (forms === null) return false;
  const all = [loginPath, ...BUILT_IN_PUBLIC, ...publicPaths];
  return forms.every((form) => all.some((p) => matchesPrefix(form, p)));
}

export function isApiPath(pathname: string, apiPrefix = "/api"): boolean {
  const lower = apiPrefix.toLowerCase();
  const forms = pathForms(pathname) ?? [pathname];
  let decoded = pathname;
  try {
    decoded = decodeURIComponent(pathname);
  } catch {
    // keep raw
  }
  return [...forms, decoded].some((form) => matchesPrefix(form.toLowerCase(), lower));
}

/**
 * Pure routing decision. Only checks session-cookie *presence*; validating
 * the token is the upstream API's job.
 */
export function decideAuth(input: DecideAuthInput): AuthDecision {
  if (isPublicPath(input.pathname, input.publicPaths, input.loginPath)) return { action: "continue" };
  if (input.hasSession) return { action: "continue" };
  if (isApiPath(input.pathname, input.apiPrefix)) return { action: "unauthorized" };
  const next = safeRedirectPath(`${input.pathname}${input.search}`, { fallback: "" });
  const location = next === "" || next === "/" ? input.loginPath : `${input.loginPath}?next=${encodeURIComponent(next)}`;
  return { action: "redirect", location };
}

export interface AuthContinueContext {
  /** Copy of the request headers plus `x-nonce` and `Content-Security-Policy`. */
  requestHeaders: Headers;
  nonce: string;
  csp: string | null;
}

export interface AuthProxyOptions {
  publicPaths: readonly string[];
  loginPath: string;
  sessionCookieName?: string;
  /** `false` disables CSP generation. */
  csp?: CspOptions | false;
  apiPrefix?: string;
  /** If set, login redirects are absolute on this origin; otherwise a relative `Location` is used. */
  publicOrigin?: string;
}

export type AuthProxy = (
  request: Request,
  next?: (context: AuthContinueContext) => Response,
) => Response | undefined;

function withHeader(response: Response, name: string, value: string): Response {
  try {
    response.headers.set(name, value);
    return response;
  } catch {
    const copy = new Response(response.body, response);
    copy.headers.set(name, value);
    return copy;
  }
}

/** Per-request nonce + CSP and the request headers to hand to the app. */
export function prepareCspRequest(
  request: Request,
  csp: CspOptions | false = {},
): AuthContinueContext {
  const nonce = generateNonce();
  const requestHeaders = new Headers(request.headers);
  requestHeaders.delete(NONCE_HEADER);
  if (csp === false) return { requestHeaders, nonce, csp: null };
  const policy = buildCsp(nonce, csp);
  requestHeaders.set(NONCE_HEADER, nonce);
  requestHeaders.set("Content-Security-Policy", policy);
  return { requestHeaders, nonce, csp: policy };
}

/**
 * Auth gate for Next.js 16 `proxy.ts`. Returns a `Response` to short-circuit
 * (JSON 401 for API paths, redirect to `loginPath?next=` for pages). To
 * continue, pass `next` (e.g. wrapping `NextResponse.next`) to receive the
 * nonce-carrying request headers; without `next`, `undefined` means continue.
 */
export function createAuthProxy(options: AuthProxyOptions): AuthProxy {
  if (safeRedirectPath(options.loginPath, { fallback: "", disallowPrefixes: [] }) !== options.loginPath ||
      options.loginPath.includes("?") || options.loginPath.includes("#")) {
    throw new TypeError("createAuthProxy: loginPath must be a plain relative path like /login");
  }
  let publicOrigin: string | undefined;
  if (options.publicOrigin !== undefined) {
    try {
      [publicOrigin] = normalizeOrigins([options.publicOrigin]);
    } catch {
      throw new TypeError("createAuthProxy: publicOrigin must be a bare https origin like https://app.example.com");
    }
  }
  const cspOptions = options.csp ?? {};

  return function authProxy(request, next) {
    const prepared = prepareCspRequest(request, cspOptions);
    const url = new URL(request.url);
    const cookieName = options.sessionCookieName ?? defaultSessionCookieName();
    const decision = decideAuth({
      pathname: url.pathname,
      search: url.search,
      hasSession: readCookie(request, cookieName) !== null,
      publicPaths: options.publicPaths,
      loginPath: options.loginPath,
      ...(options.apiPrefix === undefined ? {} : { apiPrefix: options.apiPrefix }),
    });

    let response: Response | undefined;
    if (decision.action === "unauthorized") {
      response = errorResponse(401, "UNAUTHORIZED", "Authentication required", resolveCorrelationId(request));
    } else if (decision.action === "redirect") {
      const location = publicOrigin === undefined ? decision.location : new URL(decision.location, publicOrigin).href;
      response = new Response(null, { status: 307, headers: { Location: location, "Cache-Control": "no-store" } });
    } else if (next !== undefined) {
      response = next(prepared);
    }
    if (response === undefined) return undefined;
    return prepared.csp === null ? response : withHeader(response, "Content-Security-Policy", prepared.csp);
  };
}
