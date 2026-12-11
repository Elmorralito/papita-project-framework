import { isApiError } from "./errors.js";
import { IDEMPOTENCY_KEY_PATTERN } from "./headers.js";

/** Fresh idempotency key (UUID v4 from the Web Crypto API). */
export function generateIdempotencyKey(): string {
  return globalThis.crypto.randomUUID();
}

/** True when `key` is acceptable to the backend's idempotency layer. */
export function isValidIdempotencyKey(key: unknown): key is string {
  return typeof key === "string" && IDEMPOTENCY_KEY_PATTERN.test(key);
}

export interface WithIdempotencyOptions {
  /** Reuse an existing key (e.g. one persisted across a page reload). Generated otherwise. */
  key?: string;
  /** Extra attempts after the first one. Defaults to 2. */
  retries?: number;
  /** Decide whether a failure is worth retrying. Defaults to {@link isRetryableError}. */
  shouldRetry?: (error: unknown, attempt: number) => boolean;
  /** Delay before retry `attempt` (1-based). Defaults to exponential backoff honoring `Retry-After`. */
  retryDelayMs?: (attempt: number, error: unknown) => number;
  /** Abort pending retries. */
  signal?: AbortSignal;
}

const MAX_DELAY_MS = 30_000;

/**
 * Failures where replaying the same key is safe and useful: network errors, timeouts,
 * 408/429/5xx, and `IDEMPOTENCY_IN_PROGRESS` (an earlier attempt is still running).
 */
export function isRetryableError(error: unknown): boolean {
  if (!isApiError(error)) return false;
  if (error.errorCode === "IDEMPOTENCY_IN_PROGRESS") return true;
  if (error.status === 0) return error.errorCode === "NETWORK_ERROR" || error.errorCode === "TIMEOUT";
  return error.status === 408 || error.status === 429 || (error.status >= 500 && error.status !== 501);
}

function defaultDelay(attempt: number, error: unknown): number {
  if (isApiError(error) && error.retryAfterSeconds !== null) {
    return Math.min(error.retryAfterSeconds * 1000, MAX_DELAY_MS);
  }
  return Math.min(250 * 2 ** (attempt - 1), MAX_DELAY_MS);
}

function abortReason(signal: AbortSignal): unknown {
  return signal.reason ?? new DOMException("The operation was aborted.", "AbortError");
}

function sleep(ms: number, signal: AbortSignal | undefined): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(abortReason(signal));
      return;
    }
    const onAbort = (): void => {
      clearTimeout(timer);
      reject(abortReason(signal!));
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, Math.max(0, ms));
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

/**
 * Run one logical submit. A single idempotency key is created up front and passed to every
 * attempt, so a retry after a lost response replays the original write instead of repeating it.
 *
 * @example
 * await withIdempotency((key) => api.post("/orders", draft, { idempotencyKey: key }));
 */
export async function withIdempotency<T>(
  fn: (idempotencyKey: string, attempt: number) => Promise<T>,
  options: WithIdempotencyOptions = {},
): Promise<T> {
  const key = options.key ?? generateIdempotencyKey();
  if (!isValidIdempotencyKey(key)) {
    throw new TypeError("withIdempotency: key must match the idempotency key pattern.");
  }
  const retries = Math.max(0, Math.floor(options.retries ?? 2));
  const shouldRetry = options.shouldRetry ?? isRetryableError;
  const delay = options.retryDelayMs ?? defaultDelay;

  for (let attempt = 0; ; attempt += 1) {
    if (options.signal?.aborted) throw abortReason(options.signal);
    try {
      return await fn(key, attempt);
    } catch (error) {
      if (attempt >= retries || !shouldRetry(error, attempt)) throw error;
      await sleep(delay(attempt + 1, error), options.signal);
    }
  }
}
