import { clearSessionCookie, defaultSessionCookieName, readCookie } from "./cookies.js";
import { CORRELATION_HEADER, IDEMPOTENCY_HEADER, isSafeMethod } from "./constants.js";
import { errorResponse, isValidCorrelationId, resolveCorrelationId } from "./envelope.js";
import { checkTrustedSameOrigin, normalizeOrigins } from "./origin.js";

export interface BffProxyOptions {
  /** Server-only upstream origin, e.g. `http://api.example.internal:8000`. No path, query or credentials. */
  upstreamOrigin: string;
  /** Upstream path every proxied request is confined to. Default `/api/v1`. */
  upstreamPrefix?: string;
  /** Optional allow-list of sub-prefixes under `upstreamPrefix`, e.g. `["/items", "/reports"]`. */
  allowPrefixes?: readonly string[];
  /** Request body limit in bytes. Default 1 MiB. */
  maxBodyBytes?: number;
  /** Session cookie name. Defaults to `defaultSessionCookieName()`. */
  sessionCookie?: string;
  /** Reject requests without a session cookie with 401. Default `true`. */
  requireSession?: boolean;
  /** Time to upstream response headers. Default 30 000 ms. */
  timeoutMs?: number;
  fetch?: typeof fetch;
  /** Media types accepted on unsafe methods. Default `["application/json"]`. */
  allowedContentTypes?: readonly string[];
  /** Extra origins trusted by the CSRF check (see `isTrustedSameOrigin`). */
  trustedOrigins?: readonly string[];
  /** Require `Idempotency-Key` on POST/PUT/PATCH/DELETE. Default `true`. */
  requireIdempotencyKey?: boolean;
  /** Browser-facing mount path (e.g. `/api/proxy`) used to rewrite upstream `Location` headers. */
  mountPath?: string;
  /** Append a session-clearing `Set-Cookie` when upstream answers 401. Default `false`. */
  clearSessionOnUpstream401?: boolean;
  /**
   * CSP attached to every proxied response so upstream content can never run
   * as a document on the app origin. `null` disables it. Default
   * `default-src 'none'; frame-ancestors 'none'; sandbox`.
   */
  responseCsp?: string | null;
}

export interface BffProxyParams {
  path: string[];
}

export type BffProxyHandler = (
  request: Request,
  params: BffProxyParams | Promise<BffProxyParams>,
) => Promise<Response>;

const ALLOWED_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"] as const;
const FORWARD_REQUEST_HEADERS = [
  "accept",
  "accept-language",
  "content-type",
  "if-match",
  "if-none-match",
] as const;
const FORWARD_RESPONSE_HEADERS = [
  "content-type",
  "content-disposition",
  "etag",
  "retry-after",
  "cache-control",
] as const;
const NULL_BODY_STATUSES = new Set([101, 103, 204, 205, 304]);
const IDEMPOTENCY_KEY_RE = /^[A-Za-z0-9._:-]{8,128}$/;
const PATH_PART_RE = /^(?:\/[A-Za-z0-9._~-]+)+$/;
const MEDIA_TYPE_RE = /^[a-z0-9!#$&^_.+-]+\/[a-z0-9!#$&^_.+-]+$/;
const MAX_SEGMENTS = 64;
const MAX_SEGMENT_LENGTH = 1024;
const MAX_URL_LENGTH = 8192;
const DEFAULT_RESPONSE_CSP = "default-src 'none'; frame-ancestors 'none'; sandbox";
// C0 controls, DEL and C1 controls.
const CONTROL_RE = /[\u0000-\u001F\u007F-\u009F]/;
const ENCODED_SEPARATOR_RE = /%(?:2f|5c)/i;

class BodyTooLargeError extends Error {}

function validatePrefix(value: string, label: string): string {
  if (!PATH_PART_RE.test(value) || value.split("/").some((s) => s === "." || s === "..")) {
    throw new TypeError(`createBffProxy: ${label} must look like "/a/b" without dot segments`);
  }
  return value;
}

function validateUpstreamOrigin(raw: string): string {
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    throw new TypeError("createBffProxy: upstreamOrigin must be an absolute URL");
  }
  if (
    (url.protocol !== "http:" && url.protocol !== "https:") ||
    url.username !== "" ||
    url.password !== "" ||
    url.pathname !== "/" ||
    url.search !== "" ||
    url.hash !== ""
  ) {
    throw new TypeError("createBffProxy: upstreamOrigin must be a bare http(s) origin");
  }
  return url.origin;
}

function isUnsafeSegmentForm(value: string): boolean {
  return (
    value === "" ||
    value === "." ||
    value === ".." ||
    value.includes("/") ||
    value.includes("\\") ||
    CONTROL_RE.test(value) ||
    ENCODED_SEPARATOR_RE.test(value)
  );
}

/**
 * Validates catch-all segments (already percent-decoded once, as Next.js
 * provides them) and returns them percent-encoded, or `null` if any segment
 * is unsafe in its raw form or any further-decoded form. A segment whose
 * further decoding is malformed (e.g. a literal `100%`) is rejected too.
 */
export function encodePathSegments(segments: readonly unknown[]): string[] | null {
  if (segments.length === 0 || segments.length > MAX_SEGMENTS) return null;
  const out: string[] = [];
  for (const segment of segments) {
    if (typeof segment !== "string" || segment.length > MAX_SEGMENT_LENGTH) return null;
    let current = segment;
    for (let round = 0; round < 4; round += 1) {
      if (isUnsafeSegmentForm(current)) return null;
      let decoded: string;
      try {
        decoded = decodeURIComponent(current);
      } catch {
        return null;
      }
      if (decoded === current) break;
      current = decoded;
    }
    out.push(encodeURIComponent(segment));
  }
  return out;
}

/**
 * Builds the upstream URL for a set of decoded catch-all segments and the
 * incoming query string (copied verbatim, so repeated keys and their order
 * survive). Returns `null` if the result escapes `upstreamPrefix` or the
 * allow-list.
 */
export function buildUpstreamUrl(
  upstreamOrigin: string,
  upstreamPrefix: string,
  segments: readonly unknown[],
  search: string,
  allowPrefixes?: readonly string[],
): URL | null {
  const encoded = encodePathSegments(segments);
  if (encoded === null) return null;
  const url = new URL(`${upstreamPrefix}/${encoded.join("/")}`, upstreamOrigin);
  if (url.origin !== upstreamOrigin || !url.pathname.startsWith(`${upstreamPrefix}/`)) return null;
  if (allowPrefixes !== undefined) {
    const allowed = allowPrefixes.some((p) => {
      const full = `${upstreamPrefix}${p}`;
      return url.pathname === full || url.pathname.startsWith(`${full}/`);
    });
    if (!allowed) return null;
  }
  url.search = search;
  return url;
}

function mediaType(contentType: string | null): string | null {
  if (contentType === null) return null;
  const type = contentType.split(";", 1)[0]?.trim().toLowerCase() ?? "";
  return type === "" ? null : type;
}

async function readBodyLimited(request: Request, limit: number): Promise<Uint8Array<ArrayBuffer>> {
  const declared = request.headers.get("content-length");
  if (declared !== null && /^\d+$/.test(declared) && Number(declared) > limit) throw new BodyTooLargeError();
  if (request.body === null) return new Uint8Array(0);
  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > limit) {
      await reader.cancel().catch(() => undefined);
      throw new BodyTooLargeError();
    }
    chunks.push(value);
  }
  const body = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return body;
}

function safeLocation(
  location: string,
  upstreamPrefix: string,
  mountPath: string | undefined,
): string | null {
  if (
    !location.startsWith("/") ||
    location.startsWith("//") ||
    location.includes("\\") ||
    CONTROL_RE.test(location) ||
    /\s/.test(location)
  ) {
    return null;
  }
  let parsed: URL;
  try {
    parsed = new URL(location, "https://location.invalid");
  } catch {
    return null;
  }
  if (parsed.origin !== "https://location.invalid") return null;
  let path = parsed.pathname;
  if (path.startsWith("//")) return null;
  if (mountPath !== undefined && (path === upstreamPrefix || path.startsWith(`${upstreamPrefix}/`))) {
    path = mountPath + path.slice(upstreamPrefix.length);
  }
  return `${path}${parsed.search}${parsed.hash}`;
}

/**
 * Hardened BFF proxy for a Next.js catch-all route handler. Web-standard only:
 * runs on Node and Edge.
 */
export function createBffProxy(options: BffProxyOptions): BffProxyHandler {
  const upstreamOrigin = validateUpstreamOrigin(options.upstreamOrigin);
  const upstreamPrefix = validatePrefix(options.upstreamPrefix ?? "/api/v1", "upstreamPrefix");
  const allowPrefixes = options.allowPrefixes?.map((p) => validatePrefix(p, "allowPrefixes entries"));
  const mountPath = options.mountPath === undefined ? undefined : validatePrefix(options.mountPath, "mountPath");
  const maxBodyBytes = options.maxBodyBytes ?? 1_048_576;
  if (!Number.isInteger(maxBodyBytes) || maxBodyBytes < 0) {
    throw new RangeError("createBffProxy: maxBodyBytes must be a non-negative integer");
  }
  const timeoutMs = options.timeoutMs ?? 30_000;
  if (!Number.isFinite(timeoutMs) || timeoutMs <= 0) throw new RangeError("createBffProxy: timeoutMs must be > 0");
  const allowedContentTypes = new Set(
    (options.allowedContentTypes ?? ["application/json"]).map((t) => {
      const lower = t.trim().toLowerCase();
      if (!MEDIA_TYPE_RE.test(lower)) throw new TypeError("createBffProxy: invalid allowedContentTypes entry");
      return lower;
    }),
  );
  const trustedOrigins = normalizeOrigins(options.trustedOrigins);
  const requireSession = options.requireSession ?? true;
  const requireIdempotencyKey = options.requireIdempotencyKey ?? true;
  const responseCsp = options.responseCsp === undefined ? DEFAULT_RESPONSE_CSP : options.responseCsp;
  const fetchImpl: typeof fetch = options.fetch ?? ((input, init) => globalThis.fetch(input, init));

  return async function bffProxy(request, paramsInput) {
    const correlationId = resolveCorrelationId(request);
    const fail = (status: number, code: string, message: string, extra?: HeadersInit) =>
      errorResponse(status, code, message, correlationId, extra);

    const method = request.method.toUpperCase();
    if (!(ALLOWED_METHODS as readonly string[]).includes(method)) {
      return fail(405, "METHOD_NOT_ALLOWED", "Method not allowed", { Allow: ALLOWED_METHODS.join(", ") });
    }

    let incoming: URL;
    let params: BffProxyParams;
    try {
      incoming = new URL(request.url);
      params = await paramsInput;
    } catch {
      return fail(400, "INVALID_PATH", "Invalid request path");
    }
    if (request.url.length > MAX_URL_LENGTH) return fail(414, "URI_TOO_LONG", "Request URL too long");
    const path: unknown = params?.path;
    const target = Array.isArray(path)
      ? buildUpstreamUrl(upstreamOrigin, upstreamPrefix, path, incoming.search, allowPrefixes)
      : null;
    if (target === null) return fail(404, "NOT_FOUND", "Not found");

    const cookieName = options.sessionCookie ?? defaultSessionCookieName();
    const token = readCookie(request, cookieName);
    if (token === null && requireSession) return fail(401, "UNAUTHORIZED", "Authentication required");

    const headers = new Headers();
    for (const name of FORWARD_REQUEST_HEADERS) {
      const value = request.headers.get(name);
      if (value !== null) headers.set(name, value);
    }
    headers.set(CORRELATION_HEADER, correlationId);
    if (token !== null) headers.set("Authorization", `Bearer ${token}`);

    let body: Uint8Array<ArrayBuffer> | undefined;
    if (!isSafeMethod(method)) {
      if (!checkTrustedSameOrigin(request, trustedOrigins)) {
        return fail(403, "CSRF_REJECTED", "Cross-site request rejected");
      }
      const type = mediaType(request.headers.get("content-type"));
      if (type !== null && !allowedContentTypes.has(type)) {
        return fail(415, "UNSUPPORTED_MEDIA_TYPE", "Unsupported content type");
      }
      const idempotencyKey = request.headers.get(IDEMPOTENCY_HEADER);
      if (idempotencyKey !== null) {
        if (!IDEMPOTENCY_KEY_RE.test(idempotencyKey)) {
          return fail(400, "INVALID_IDEMPOTENCY_KEY", "Idempotency-Key is malformed");
        }
        headers.set(IDEMPOTENCY_HEADER, idempotencyKey);
      } else if (requireIdempotencyKey) {
        return fail(400, "IDEMPOTENCY_KEY_REQUIRED", "Idempotency-Key header is required");
      }
      try {
        body = await readBodyLimited(request, maxBodyBytes);
      } catch (error) {
        if (error instanceof BodyTooLargeError) {
          return fail(413, "PAYLOAD_TOO_LARGE", "Request body too large");
        }
        return fail(400, "INVALID_BODY", "Request body could not be read");
      }
      if (body.byteLength > 0 && type === null) {
        return fail(415, "UNSUPPORTED_MEDIA_TYPE", "Content-Type is required");
      }
      if (body.byteLength === 0) body = undefined;
    }

    const controller = new AbortController();
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, timeoutMs);
    const onClientAbort = () => controller.abort();
    if (request.signal?.aborted === true) controller.abort();
    else request.signal?.addEventListener("abort", onClientAbort, { once: true });

    let upstream: Response;
    try {
      const init: RequestInit = { method, headers, redirect: "manual", cache: "no-store", signal: controller.signal };
      if (body !== undefined) init.body = body;
      upstream = await fetchImpl(target, init);
    } catch {
      return timedOut
        ? fail(504, "UPSTREAM_TIMEOUT", "Upstream did not respond in time")
        : fail(502, "UPSTREAM_UNAVAILABLE", "Upstream request failed");
    } finally {
      clearTimeout(timer);
    }

    if (upstream.status < 200 || upstream.status > 599) {
      await upstream.body?.cancel().catch(() => undefined);
      return fail(502, "UPSTREAM_INVALID_RESPONSE", "Upstream returned an invalid response");
    }

    const out = new Headers();
    for (const name of FORWARD_RESPONSE_HEADERS) {
      const value = upstream.headers.get(name);
      if (value !== null) out.set(name, value);
    }
    if (!out.has("cache-control")) out.set("Cache-Control", "no-store");
    const upstreamCorrelation = upstream.headers.get(CORRELATION_HEADER);
    out.set(CORRELATION_HEADER, isValidCorrelationId(upstreamCorrelation) ? upstreamCorrelation : correlationId);
    const location = upstream.headers.get("location");
    if (location !== null) {
      const safe = safeLocation(location, upstreamPrefix, mountPath);
      if (safe !== null) out.set("Location", safe);
    }
    out.set("X-Content-Type-Options", "nosniff");
    if (responseCsp !== null) out.set("Content-Security-Policy", responseCsp);
    if (upstream.status === 401 && options.clearSessionOnUpstream401 === true) {
      clearSessionCookie(out, { name: cookieName });
    }

    const nullBody = method === "HEAD" || NULL_BODY_STATUSES.has(upstream.status);
    if (nullBody) await upstream.body?.cancel().catch(() => undefined);
    return new Response(nullBody ? null : upstream.body, { status: upstream.status, headers: out });
  };
}

/**
 * Convenience wrapper exposing per-method handlers with the Next.js 16
 * route-handler signature (`context.params` is a Promise).
 */
export function createBffRouteHandlers(options: BffProxyOptions) {
  const proxy = createBffProxy(options);
  const handler = (request: Request, context: { params: Promise<BffProxyParams> | BffProxyParams }) =>
    proxy(request, context.params);
  return { GET: handler, HEAD: handler, POST: handler, PUT: handler, PATCH: handler, DELETE: handler };
}
