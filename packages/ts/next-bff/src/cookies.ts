import { DEFAULT_INSECURE_SESSION_COOKIE, DEFAULT_SESSION_COOKIE, readEnv } from "./constants.js";

/** RFC 6265 `token` (cookie-name). */
const COOKIE_NAME_RE = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/;
/** RFC 6265 `cookie-octet`: no CTLs, whitespace, DQUOTE, comma, semicolon or backslash. */
const COOKIE_VALUE_RE = /^[\x21\x23-\x2B\x2D-\x3A\x3C-\x5B\x5D-\x7E]*$/;
const COOKIE_PATH_RE = /^\/[\x21-\x3A\x3C-\x7E]*$/;
/** Browsers drop cookies whose name+value exceed ~4096 bytes. */
const MAX_COOKIE_BYTES = 4096;

export const SESSION_MAX_AGE_BOUNDS = { min: 60, max: 60 * 60 * 24 * 7 } as const;
/** Browsers cap Max-Age at 400 days. */
const MAX_AGE_HARD_CAP = 60 * 60 * 24 * 400;

export type SameSite = "Strict" | "Lax" | "None";

export interface CookieAttributes {
  maxAge?: number;
  expires?: Date;
  path?: string;
  httpOnly?: boolean;
  secure?: boolean;
  sameSite?: SameSite;
}

/**
 * True only when NODE_ENV is not "production" AND PAPITA_INSECURE_COOKIES is
 * exactly "1". Every other combination keeps cookies `Secure`.
 */
export function insecureCookiesAllowed(): boolean {
  return readEnv("NODE_ENV") !== "production" && readEnv("PAPITA_INSECURE_COOKIES") === "1";
}

/**
 * `secure: true` always wins. `secure: false` (or omitted) only turns
 * `Secure` off when the insecure-dev switch is active.
 */
export function resolveSecure(secure?: boolean): boolean {
  if (secure === true) return true;
  return !insecureCookiesAllowed();
}

/** Default session cookie name for the current mode (`__Host-` needs `Secure`). */
export function defaultSessionCookieName(): string {
  return insecureCookiesAllowed() ? DEFAULT_INSECURE_SESSION_COOKIE : DEFAULT_SESSION_COOKIE;
}

export function isValidCookieName(name: string): boolean {
  return COOKIE_NAME_RE.test(name);
}

export function isValidCookieValue(value: string): boolean {
  return COOKIE_VALUE_RE.test(value);
}

/** Clamps a lifetime to `[min, max]`; non-finite input yields `min`. */
export function clampMaxAge(
  seconds: unknown,
  bounds: { min: number; max: number } = SESSION_MAX_AGE_BOUNDS,
): number {
  const raw = typeof seconds === "number" ? seconds : Number(seconds);
  if (!Number.isFinite(raw)) return bounds.min;
  return Math.min(bounds.max, Math.max(bounds.min, Math.trunc(raw)));
}

/**
 * Strict `Set-Cookie` serializer. Throws on invalid names/values/paths and on
 * prefix rules: `__Host-` requires Secure, Path=/ (and never has Domain);
 * `__Secure-` requires Secure; SameSite=None requires Secure.
 */
export function serializeCookie(name: string, value: string, attrs: CookieAttributes = {}): string {
  if (!isValidCookieName(name)) throw new TypeError("serializeCookie: invalid cookie name");
  if (!isValidCookieValue(value)) throw new TypeError("serializeCookie: invalid cookie value");
  const path = attrs.path ?? "/";
  if (!COOKIE_PATH_RE.test(path)) throw new TypeError("serializeCookie: invalid cookie path");
  const secure = attrs.secure === true;
  if (name.startsWith("__Host-") && (!secure || path !== "/")) {
    throw new TypeError("serializeCookie: __Host- cookies require Secure and Path=/");
  }
  if (name.startsWith("__Secure-") && !secure) {
    throw new TypeError("serializeCookie: __Secure- cookies require Secure");
  }
  if (attrs.sameSite === "None" && !secure) {
    throw new TypeError("serializeCookie: SameSite=None requires Secure");
  }
  if (name.length + value.length + 1 > MAX_COOKIE_BYTES) {
    throw new RangeError("serializeCookie: cookie exceeds 4096 bytes");
  }

  const parts = [`${name}=${value}`, `Path=${path}`];
  if (attrs.maxAge !== undefined) {
    if (!Number.isInteger(attrs.maxAge) || attrs.maxAge < 0) {
      throw new RangeError("serializeCookie: maxAge must be a non-negative integer");
    }
    parts.push(`Max-Age=${Math.min(attrs.maxAge, MAX_AGE_HARD_CAP)}`);
  }
  if (attrs.expires !== undefined) {
    if (Number.isNaN(attrs.expires.getTime())) throw new RangeError("serializeCookie: invalid expires");
    parts.push(`Expires=${attrs.expires.toUTCString()}`);
  }
  if (attrs.httpOnly === true) parts.push("HttpOnly");
  if (secure) parts.push("Secure");
  if (attrs.sameSite !== undefined) parts.push(`SameSite=${attrs.sameSite}`);
  return parts.join("; ");
}

/**
 * Parses a `Cookie` request header. The first occurrence of a name wins
 * (browsers send the most specific path first). Pairs with invalid names or
 * values are skipped.
 */
export function parseCookieHeader(header: string | null | undefined): Map<string, string> {
  const out = new Map<string, string>();
  if (!header) return out;
  for (const part of header.split(";")) {
    const eq = part.indexOf("=");
    if (eq <= 0) continue;
    const name = part.slice(0, eq).trim();
    let value = part.slice(eq + 1).trim();
    if (value.length >= 2 && value.startsWith('"') && value.endsWith('"')) value = value.slice(1, -1);
    if (!isValidCookieName(name) || !isValidCookieValue(value) || out.has(name)) continue;
    out.set(name, value);
  }
  return out;
}

/** Reads one cookie from the request; `null` when absent, empty or malformed. */
export function readCookie(request: Request, name: string): string | null {
  const value = parseCookieHeader(request.headers.get("cookie")).get(name);
  return value === undefined || value === "" ? null : value;
}

export interface SessionCookieOptions {
  /** Defaults to `__Host-session` (or `session` under the insecure-dev switch). */
  name?: string;
  maxAgeSeconds?: number;
  /** `true` forces Secure; `false` is ignored unless the insecure-dev switch is on. */
  secure?: boolean;
}

/** `__Host-` / `__Secure-` cookies are only accepted by browsers with `Secure`. */
export function hasSecurePrefix(name: string): boolean {
  return name.startsWith("__Host-") || name.startsWith("__Secure-");
}

function sessionAttrs(opts: SessionCookieOptions): { name: string; secure: boolean } {
  const secure = resolveSecure(opts.secure);
  // Same default as the readers (`readSessionToken`, the proxy, the auth gate), so an explicit
  // `secure: true` under the insecure-dev switch still writes the name they read.
  const name = opts.name ?? defaultSessionCookieName();
  return { name, secure: secure || hasSecurePrefix(name) };
}

/**
 * Appends the session `Set-Cookie`: HttpOnly, SameSite=Strict, Path=/,
 * Secure (unless the dev switch), Max-Age clamped to SESSION_MAX_AGE_BOUNDS.
 */
export function setSessionCookie(headers: Headers, token: string, opts: SessionCookieOptions = {}): void {
  if (token === "") throw new TypeError("setSessionCookie: token must not be empty");
  const { name, secure } = sessionAttrs(opts);
  headers.append(
    "Set-Cookie",
    serializeCookie(name, token, {
      path: "/",
      httpOnly: true,
      secure,
      sameSite: "Strict",
      maxAge: clampMaxAge(opts.maxAgeSeconds ?? SESSION_MAX_AGE_BOUNDS.max),
    }),
  );
}

/** Appends a `Set-Cookie` that expires the session cookie immediately. */
export function clearSessionCookie(headers: Headers, opts: Omit<SessionCookieOptions, "maxAgeSeconds"> = {}): void {
  const { name, secure } = sessionAttrs(opts);
  headers.append(
    "Set-Cookie",
    serializeCookie(name, "", {
      path: "/",
      httpOnly: true,
      secure,
      sameSite: "Strict",
      maxAge: 0,
      expires: new Date(0),
    }),
  );
}

/** Reads the session token using the same default name as `setSessionCookie`. */
export function readSessionToken(request: Request, name?: string): string | null {
  return readCookie(request, name ?? defaultSessionCookieName());
}
