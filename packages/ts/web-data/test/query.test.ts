import { describe, expect, it, vi } from "vitest";

import { ApiError } from "@papita/web-core";

import {
  DEFAULT_GC_TIME_MS,
  DEFAULT_STALE_TIME_MS,
  MAX_QUERY_RETRIES,
  createAppQueryClient,
  idempotentMutation,
  queryRetryPolicy,
} from "../src/index.js";

const noDelay = () => 0;

const apiError = (status: number, errorCode = "ERR") =>
  new ApiError({ status, errorCode, message: "failed", correlationId: null, retryAfterSeconds: null });

describe("queryRetryPolicy", () => {
  it("retries a retryable failure while under the limit", () => {
    expect(queryRetryPolicy(0, apiError(503))).toBe(true);
    expect(queryRetryPolicy(MAX_QUERY_RETRIES - 1, apiError(503))).toBe(true);
  });

  it("stops at the limit even for retryable failures", () => {
    expect(queryRetryPolicy(MAX_QUERY_RETRIES, apiError(503))).toBe(false);
  });

  it("does not retry a 4xx that will not change", () => {
    expect(queryRetryPolicy(0, apiError(404, "NOT_FOUND"))).toBe(false);
    expect(queryRetryPolicy(0, apiError(422, "VALIDATION_ERROR"))).toBe(false);
  });

  it("retries rate limiting and timeouts", () => {
    expect(queryRetryPolicy(0, apiError(429, "RATE_LIMITED"))).toBe(true);
    expect(queryRetryPolicy(0, new ApiError({ status: 0, errorCode: "TIMEOUT", message: "t" }))).toBe(true);
  });

  it("does not retry non-API errors", () => {
    expect(queryRetryPolicy(0, new Error("boom"))).toBe(false);
  });
});

describe("createAppQueryClient", () => {
  it("applies the framework defaults", () => {
    const client = createAppQueryClient();
    const defaults = client.getDefaultOptions();
    expect(defaults.queries?.staleTime).toBe(DEFAULT_STALE_TIME_MS);
    expect(defaults.queries?.gcTime).toBe(DEFAULT_GC_TIME_MS);
    expect(defaults.queries?.refetchOnWindowFocus).toBe(false);
    expect(defaults.queries?.retry).toBe(queryRetryPolicy);
    expect(defaults.mutations?.retry).toBe(false);
  });

  it("accepts custom stale and gc times", () => {
    const defaults = createAppQueryClient({ staleTimeMs: 1000, gcTimeMs: 2000 }).getDefaultOptions();
    expect(defaults.queries?.staleTime).toBe(1000);
    expect(defaults.queries?.gcTime).toBe(2000);
  });
});

describe("idempotentMutation", () => {
  it("submits once and returns the result when nothing fails", async () => {
    const submit = vi.fn(async (variables: { amount: string }, _key: string) => ({ id: variables.amount }));
    const mutate = idempotentMutation(submit, { retryDelayMs: noDelay });
    await expect(mutate({ amount: "10.00" })).resolves.toEqual({ id: "10.00" });
    expect(submit).toHaveBeenCalledTimes(1);
  });

  it("replays the same idempotency key on every retry of one submit", async () => {
    const keys: string[] = [];
    const submit = vi
      .fn<(variables: unknown, key: string) => Promise<string>>()
      .mockImplementation(async (_variables, key) => {
        keys.push(key);
        if (keys.length < 3) throw apiError(503);
        return "ok";
      });
    const mutate = idempotentMutation(submit, { retryDelayMs: noDelay });
    await expect(mutate({})).resolves.toBe("ok");
    expect(keys).toHaveLength(3);
    expect(new Set(keys).size).toBe(1);
  });

  it("uses a fresh key for each separate submit", async () => {
    const keys: string[] = [];
    const submit = async (_variables: unknown, key: string) => {
      keys.push(key);
      return "ok";
    };
    const mutate = idempotentMutation(submit, { retryDelayMs: noDelay });
    await mutate({});
    await mutate({});
    expect(keys[0]).not.toBe(keys[1]);
  });

  it("does not retry a non-retryable failure", async () => {
    const submit = vi.fn(async () => {
      throw apiError(409, "CONFLICT");
    });
    const mutate = idempotentMutation(submit, { retryDelayMs: noDelay });
    await expect(mutate({})).rejects.toMatchObject({ errorCode: "CONFLICT" });
    expect(submit).toHaveBeenCalledTimes(1);
  });

  it("gives up after the configured retries", async () => {
    const submit = vi.fn(async () => {
      throw apiError(500);
    });
    const mutate = idempotentMutation(submit, { retries: 1, retryDelayMs: noDelay });
    await expect(mutate({})).rejects.toMatchObject({ status: 500 });
    expect(submit).toHaveBeenCalledTimes(2);
  });

  it("reuses a key the caller persisted for the same logical submit", async () => {
    const persisted = "11111111-2222-4333-8444-555555555555";
    const seen: string[] = [];
    const mutate = idempotentMutation(
      async (_variables: { id: string }, key: string) => {
        seen.push(key);
        return "ok";
      },
      { key: () => persisted, retryDelayMs: noDelay },
    );
    await mutate({ id: "a" });
    expect(seen).toEqual([persisted]);
  });

  it("rejects a persisted key that does not match the idempotency pattern", async () => {
    const submit = vi.fn(async () => "ok");
    const mutate = idempotentMutation(submit, { key: () => "bad key!", retryDelayMs: noDelay });
    await expect(mutate({})).rejects.toThrow(TypeError);
    expect(submit).not.toHaveBeenCalled();
  });
});
