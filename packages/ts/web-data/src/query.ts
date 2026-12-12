/**
 * TanStack Query defaults for the framework's frontend profiles. The retry policy follows
 * `isRetryableError` from `@papita/web-core`, so a 4xx that will not change is not replayed,
 * and every mutation carries an idempotency key that survives its own retries.
 */

import { QueryClient } from "@tanstack/react-query";
import { isRetryableError, withIdempotency, isValidIdempotencyKey } from "@papita/web-core";

export const DEFAULT_STALE_TIME_MS = 30_000;
export const DEFAULT_GC_TIME_MS = 5 * 60_000;
export const MAX_QUERY_RETRIES = 2;
export const MAX_MUTATION_RETRIES = 2;

/** Retries a failed query only while it is worth retrying, and never more than `MAX_QUERY_RETRIES` times. */
export function queryRetryPolicy(failureCount: number, error: unknown): boolean {
  return failureCount < MAX_QUERY_RETRIES && isRetryableError(error);
}

export interface AppQueryClientOptions {
  readonly staleTimeMs?: number;
  readonly gcTimeMs?: number;
}

/**
 * Builds a `QueryClient` with framework defaults: a short stale time, the retry policy above,
 * no refetch on window focus, and no automatic mutation retries (mutations go through
 * {@link idempotentMutation}, which owns its retries and key).
 */
export function createAppQueryClient(options: AppQueryClientOptions = {}): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: options.staleTimeMs ?? DEFAULT_STALE_TIME_MS,
        gcTime: options.gcTimeMs ?? DEFAULT_GC_TIME_MS,
        retry: queryRetryPolicy,
        refetchOnWindowFocus: false,
      },
      mutations: {
        retry: false,
      },
    },
  });
}

export interface IdempotentMutationOptions<TVariables> {
  /** Extra attempts after the first one, for retryable failures only. Defaults to 2. */
  readonly retries?: number;
  /**
   * Reuse a key across page reloads for the same logical submit (for example one read from storage).
   * Return `undefined` to generate a fresh key.
   */
  readonly key?: (variables: TVariables) => string | undefined;
  /** Override the retry delay; defaults to the web-core backoff that honours `Retry-After`. */
  readonly retryDelayMs?: (attempt: number, error: unknown) => number;
}

/**
 * Wraps a submit function for `useMutation({ mutationFn })`. Each call to the returned function is
 * one logical submit: it gets one idempotency key, and every retry of that submit replays the same key.
 */
export function idempotentMutation<TVariables, TResult>(
  submit: (variables: TVariables, idempotencyKey: string) => Promise<TResult>,
  options: IdempotentMutationOptions<TVariables> = {},
): (variables: TVariables) => Promise<TResult> {
  return (variables) => {
    const persisted = options.key?.(variables);
    if (persisted !== undefined && !isValidIdempotencyKey(persisted)) {
      return Promise.reject(new TypeError("idempotentMutation: key does not match the idempotency key pattern."));
    }
    return withIdempotency((key) => submit(variables, key), {
      retries: options.retries ?? MAX_MUTATION_RETRIES,
      ...(persisted === undefined ? {} : { key: persisted }),
      ...(options.retryDelayMs === undefined ? {} : { retryDelayMs: options.retryDelayMs }),
    });
  };
}
