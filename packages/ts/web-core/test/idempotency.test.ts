import { afterEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  generateIdempotencyKey,
  IDEMPOTENCY_KEY_PATTERN,
  isRetryableError,
  isValidIdempotencyKey,
  withIdempotency,
} from "../src/index.js";

const err = (status: number, errorCode = `HTTP_${String(status)}`, retryAfterSeconds: number | null = null) =>
  new ApiError({ status, errorCode, message: "m", retryAfterSeconds });

afterEach(() => {
  vi.useRealTimers();
});

describe("generateIdempotencyKey", () => {
  it("produces unique keys accepted by the backend pattern", () => {
    const keys = new Set(Array.from({ length: 50 }, generateIdempotencyKey));
    expect(keys.size).toBe(50);
    for (const key of keys) expect(IDEMPOTENCY_KEY_PATTERN.test(key)).toBe(true);
  });

  it("validates keys", () => {
    expect(isValidIdempotencyKey("abcd-1234")).toBe(true);
    expect(isValidIdempotencyKey("abc")).toBe(false);
    expect(isValidIdempotencyKey(42)).toBe(false);
  });
});

describe("isRetryableError", () => {
  it.each([
    [err(0, "NETWORK_ERROR"), true],
    [err(0, "TIMEOUT"), true],
    [err(0, "OTHER"), false],
    [err(408), true],
    [err(429), true],
    [err(500), true],
    [err(503), true],
    [err(501), false],
    [err(409, "IDEMPOTENCY_IN_PROGRESS"), true],
    [err(409, "IDEMPOTENCY_KEY_REUSED"), false],
    [err(400), false],
    [err(422), false],
    [new Error("x"), false],
  ])("%#", (error, expected) => {
    expect(isRetryableError(error)).toBe(expected);
  });
});

describe("withIdempotency", () => {
  it("passes the same key and an attempt counter to every attempt", async () => {
    const seen: [string, number][] = [];
    const result = await withIdempotency(
      async (key, attempt) => {
        seen.push([key, attempt]);
        if (attempt < 2) throw err(503);
        return "done";
      },
      { retryDelayMs: () => 0 },
    );
    expect(result).toBe("done");
    expect(seen.map(([, a]) => a)).toEqual([0, 1, 2]);
    expect(new Set(seen.map(([k]) => k)).size).toBe(1);
  });

  it("stops after the configured retries and rethrows the last error", async () => {
    const fn = vi.fn(async () => {
      throw err(503);
    });
    await expect(withIdempotency(fn, { retries: 1, retryDelayMs: () => 0 })).rejects.toMatchObject({ status: 503 });
    expect(fn).toHaveBeenCalledTimes(2);
  });

  it("does not retry non-retryable errors", async () => {
    const fn = vi.fn(async () => {
      throw err(422);
    });
    await expect(withIdempotency(fn)).rejects.toMatchObject({ status: 422 });
    expect(fn).toHaveBeenCalledOnce();
  });

  it("honors a provided key and custom shouldRetry", async () => {
    const keys: string[] = [];
    await withIdempotency(
      async (key, attempt) => {
        keys.push(key);
        if (attempt === 0) throw new Error("custom");
        return 1;
      },
      { key: "persisted-key-1", shouldRetry: (e) => e instanceof Error, retryDelayMs: () => 0 },
    );
    expect(keys).toEqual(["persisted-key-1", "persisted-key-1"]);
  });

  it("rejects an invalid provided key", async () => {
    await expect(withIdempotency(async () => 1, { key: "bad key" })).rejects.toBeInstanceOf(TypeError);
  });

  it("backs off exponentially and honors Retry-After (capped)", async () => {
    vi.useFakeTimers();
    const errors = [err(503), err(429, "RATE_LIMITED", 3), err(429, "RATE_LIMITED", 999)];
    const times: number[] = [];
    const start = Date.now();
    const pending = withIdempotency(
      async () => {
        times.push(Date.now() - start);
        const next = errors.shift();
        if (next) throw next;
        return "ok";
      },
      { retries: 3 },
    );
    await vi.advanceTimersByTimeAsync(250);
    await vi.advanceTimersByTimeAsync(3_000);
    await vi.advanceTimersByTimeAsync(30_000);
    await expect(pending).resolves.toBe("ok");
    expect(times).toEqual([0, 250, 3_250, 33_250]);
  });

  it("aborts a pending retry delay", async () => {
    vi.useFakeTimers();
    const controller = new AbortController();
    const pending = withIdempotency(
      async () => {
        throw err(503);
      },
      { signal: controller.signal, retryDelayMs: () => 10_000 },
    );
    const assertion = expect(pending).rejects.toMatchObject({ name: "AbortError" });
    await vi.advanceTimersByTimeAsync(1);
    controller.abort();
    await assertion;
  });

  it("does not start when the signal is already aborted", async () => {
    const controller = new AbortController();
    controller.abort(new Error("stop"));
    const fn = vi.fn(async () => 1);
    await expect(withIdempotency(fn, { signal: controller.signal })).rejects.toThrow("stop");
    expect(fn).not.toHaveBeenCalled();
  });

  it("rejects a retry delay when the signal aborts between attempts", async () => {
    const controller = new AbortController();
    await expect(
      withIdempotency(
        async () => {
          controller.abort(new Error("late"));
          throw err(503);
        },
        { signal: controller.signal, retryDelayMs: () => 0 },
      ),
    ).rejects.toThrow("late");
  });
});
