import { isSafeMethod } from "./constants.js";

export interface TrustedOriginOptions {
  /**
   * Extra origins accepted as "same origin", e.g. the public app origin when
   * `request.url` is an internal address behind a reverse proxy.
   */
  trustedOrigins?: readonly string[];
}

function toOrigin(raw: string): string | null {
  if (raw === "" || raw === "null") return null;
  try {
    const url = new URL(raw);
    if (url.protocol !== "https:" && url.protocol !== "http:") return null;
    return url.origin;
  } catch {
    return null;
  }
}

const LOOPBACK_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]"]);

/** A configured origin: bare `https://host[:port]`, or `http:` for a loopback host (local development). */
function toConfiguredOrigin(raw: string): string | null {
  if (/[?#@]/.test(raw)) return null;
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    return null;
  }
  const secure = url.protocol === "https:" || (url.protocol === "http:" && LOOPBACK_HOSTS.has(url.hostname));
  if (
    !secure ||
    url.username !== "" ||
    url.password !== "" ||
    url.pathname !== "/" ||
    url.search !== "" ||
    url.hash !== ""
  ) {
    return null;
  }
  return url.origin;
}

export function normalizeOrigins(origins: readonly string[] | undefined): Set<string> {
  const out = new Set<string>();
  for (const raw of origins ?? []) {
    const origin = toConfiguredOrigin(raw);
    if (origin === null) {
      throw new TypeError("trustedOrigins entries must be bare https origins (http only for localhost)");
    }
    out.add(origin);
  }
  return out;
}

/**
 * CSRF guard for state-changing requests.
 *
 * 1. `Sec-Fetch-Site: same-origin` -> trusted. `cross-site` / `same-site` ->
 *    trusted only if `Origin` is in `trustedOrigins`.
 * 2. Otherwise (`none`, absent, unknown) compare `Origin`, then the `Referer`
 *    origin, against the request's own origin and `trustedOrigins`.
 * 3. No signal at all: safe methods pass, unsafe methods are rejected.
 */
export function isTrustedSameOrigin(request: Request, opts: TrustedOriginOptions = {}): boolean {
  const trusted = normalizeOrigins(opts.trustedOrigins);
  return checkTrustedSameOrigin(request, trusted);
}

/** Variant that takes pre-normalized origins (hot path inside the proxy). */
export function checkTrustedSameOrigin(request: Request, trusted: ReadonlySet<string>): boolean {
  let own: string | null;
  try {
    own = new URL(request.url).origin;
  } catch {
    own = null;
  }
  const originHeader = request.headers.get("origin");
  const site = request.headers.get("sec-fetch-site")?.trim().toLowerCase();

  if (site === "same-origin") return true;
  if (site === "cross-site" || site === "same-site") {
    const origin = originHeader === null ? null : toOrigin(originHeader);
    return origin !== null && trusted.has(origin);
  }

  const matches = (origin: string | null): boolean =>
    origin !== null && (origin === own || trusted.has(origin));

  if (originHeader !== null) return matches(toOrigin(originHeader));

  const referer = request.headers.get("referer");
  if (referer !== null) return matches(toOrigin(referer));

  return isSafeMethod(request.method);
}
