/** Same value as `IDEMPOTENCY_HEADER` in `@papita/web-core`. */
export const IDEMPOTENCY_HEADER = "Idempotency-Key";
/** Same value as `CORRELATION_HEADER` in `@papita/web-core`. */
export const CORRELATION_HEADER = "X-Correlation-ID";
/** Request header carrying the per-request CSP nonce to the app. */
export const NONCE_HEADER = "x-nonce";
/** Default session cookie name (secure mode). */
export const DEFAULT_SESSION_COOKIE = "__Host-session";
/** Session cookie name used only when the insecure-dev switch is active. */
export const DEFAULT_INSECURE_SESSION_COOKIE = "session";

export const SAFE_METHODS: ReadonlySet<string> = new Set(["GET", "HEAD", "OPTIONS"]);

export function isSafeMethod(method: string): boolean {
  return SAFE_METHODS.has(method.toUpperCase());
}

/** Reads an env var without assuming `process` exists (Edge, browsers). */
export function readEnv(name: string): string | undefined {
  const proc = (globalThis as { process?: { env?: Record<string, string | undefined> } }).process;
  return proc?.env?.[name];
}
