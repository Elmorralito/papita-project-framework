import { afterEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  apiPath,
  createApiClient,
  CORRELATION_HEADER,
  type FetchLike,
  IDEMPOTENCY_HEADER,
  isApiError,
  withIdempotency,
} from "../src/index.js";
import { envelope, hangingReply, json, mockFetch } from "./helpers.js";

const KEY = globalThis.crypto.randomUUID();

async function caught(promise: Promise<unknown>): Promise<unknown> {
  try {
    await promise;
  } catch (error) {
    return error;
  }
  throw new Error("expected rejection");
}

afterEach(() => {
  vi.useRealTimers();
});

describe("createApiClient: requests", () => {
  it("sends same-origin credentials and the X-Requested-With header on GET", async () => {
    const mock = mockFetch(json({ ok: true }));
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });

    await expect(api.get("/items")).resolves.toEqual({ ok: true });

    const { url, init } = mock.calls[0]!;
    expect(url).toBe("/api/items");
    expect(init.method).toBe("GET");
    expect(init.credentials).toBe("same-origin");
    expect(init.body).toBeUndefined();
    const headers = mock.headers();
    expect(headers.get("X-Requested-With")).toBe("XMLHttpRequest");
    expect(headers.get("Accept")).toBe("application/json");
    expect(headers.has(IDEMPOTENCY_HEADER)).toBe(false);
    expect(headers.has("Content-Type")).toBe(false);
  });

  it("joins absolute base URLs and normalizes slashes", async () => {
    const mock = mockFetch(json({}), json({}));
    const api = createApiClient({ baseUrl: "https://api.example.com/v1/", fetch: mock.fetch });
    await api.get("items");
    await api.get("//items".slice(1));
    expect(mock.calls.map((c) => c.url)).toEqual([
      "https://api.example.com/v1/items",
      "https://api.example.com/v1/items",
    ]);
  });

  it("serializes query params, preserving repeated keys and skipping null/undefined", async () => {
    const mock = mockFetch(json([]));
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });
    await api.get("/items?fixed=1", {
      query: { tag: ["a", "b"], q: "x y", page: 2, active: false, skip: undefined, none: null },
    });
    expect(mock.calls[0]!.url).toBe("/api/items?fixed=1&tag=a&tag=b&q=x+y&page=2&active=false");
  });

  it("drops URL fragments", async () => {
    const mock = mockFetch(json({}));
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });
    await api.get("/items#frag");
    expect(mock.calls[0]!.url).toBe("/api/items");
  });

  it.each([
    "https://other.example.com/x",
    "//other.example.com/x",
    "javascript:alert(1)",
    "/items\\..\\admin",
    "/items/../admin",
    "/items/%2e%2e/admin",
    "/./items",
    "",
  ])("rejects path %j that could escape baseUrl", async (path) => {
    const mock = mockFetch(json({}));
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });
    await expect(api.get(path)).rejects.toBeInstanceOf(TypeError);
    expect(mock.calls).toHaveLength(0);
  });

  it("apiPath encodes interpolated values as single segments", () => {
    expect(apiPath`/items/${"a/b?c#d"}/children/${7}`).toBe("/items/a%2Fb%3Fc%23d/children/7");
    expect(apiPath`/plain`).toBe("/plain");
  });

  it("merges client and per-request headers but protects reserved headers", async () => {
    const mock = mockFetch(json({}));
    const api = createApiClient({
      baseUrl: "/api",
      fetch: mock.fetch,
      headers: () => ({ "Accept-Language": "es-ES", "X-Requested-With": "spoofed" }),
    });
    await api.post(
      "/items",
      { name: "n" },
      {
        idempotencyKey: KEY,
        headers: { "X-Trace": "t1", "Content-Type": "text/plain", "Idempotency-Key": "other-key-123" },
      },
    );
    const headers = mock.headers();
    expect(headers.get("Accept-Language")).toBe("es-ES");
    expect(headers.get("X-Trace")).toBe("t1");
    expect(headers.get("X-Requested-With")).toBe("XMLHttpRequest");
    expect(headers.get("Content-Type")).toBe("application/json");
    expect(headers.get(IDEMPOTENCY_HEADER)).toBe(KEY);
  });

  it("accepts static client headers and a caller Accept override", async () => {
    const mock = mockFetch(json({}));
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch, headers: { "X-App": "a" } });
    await api.get("/x", { headers: { Accept: "application/problem+json" } });
    expect(mock.headers().get("X-App")).toBe("a");
    expect(mock.headers().get("Accept")).toBe("application/problem+json");
  });

  it.each(["post", "put", "patch"] as const)("%s sends a JSON body and the idempotency key", async (method) => {
    const mock = mockFetch(json({ id: "1" }, { status: 201 }));
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });
    await expect(api[method]("/items", { name: "n" }, { idempotencyKey: KEY })).resolves.toEqual({ id: "1" });
    const { init } = mock.calls[0]!;
    expect(init.method).toBe(method.toUpperCase());
    expect(init.body).toBe(JSON.stringify({ name: "n" }));
    expect(init.credentials).toBe("same-origin");
    expect(mock.headers().get(IDEMPOTENCY_HEADER)).toBe(KEY);
  });

  it("delete sends the key and an optional body; 204 resolves undefined", async () => {
    const mock = mockFetch(new Response(null, { status: 204 }), new Response(null, { status: 204 }));
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });
    await expect(api.delete("/items/1", { idempotencyKey: KEY })).resolves.toBeUndefined();
    await api.delete("/items", { idempotencyKey: KEY, body: { ids: ["1"] } });
    expect(mock.calls[0]!.init.body).toBeUndefined();
    expect(mock.calls[1]!.init.body).toBe('{"ids":["1"]}');
    expect(mock.headers(0).get(IDEMPOTENCY_HEADER)).toBe(KEY);
  });

  it("passes FormData bodies through without forcing a JSON content type", async () => {
    const mock = mockFetch(json({}));
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });
    const form = new FormData();
    form.set("file", new Blob(["x"]), "a.txt");
    await api.post("/upload", form, { idempotencyKey: KEY });
    expect(mock.calls[0]!.init.body).toBe(form);
    expect(mock.headers().has("Content-Type")).toBe(false);
  });

  it("keeps a caller Content-Type for raw binary bodies", async () => {
    const mock = mockFetch(json({}), json({}));
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });
    const bytes = new Uint8Array([0, 1, 2, 255]);
    await api.put("/files/1", bytes, { idempotencyKey: KEY, headers: { "Content-Type": "application/octet-stream" } });
    expect(mock.calls[0]!.init.body).toBe(bytes);
    expect(mock.headers(0).get("Content-Type")).toBe("application/octet-stream");
    await api.post("/files", new Blob(["x"], { type: "text/plain" }), {
      idempotencyKey: KEY,
      headers: { "Content-Type": "text/csv" },
    });
    expect(mock.headers(1).get("Content-Type")).toBe("text/csv");
  });

  it("drops a caller Content-Type on FormData and bodyless requests", async () => {
    const mock = mockFetch(json({}), json({}), new Response(null, { status: 204 }));
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch, headers: { "Content-Type": "text/plain" } });
    const form = new FormData();
    form.set("a", "1");
    await api.post("/upload", form, { idempotencyKey: KEY, headers: { "Content-Type": "multipart/form-data" } });
    await api.get("/items");
    await api.delete("/items/1", { idempotencyKey: KEY });
    for (const index of [0, 1, 2]) expect(mock.headers(index).has("Content-Type")).toBe(false);
  });

  it.each([undefined, "", "short", "has space in it", "x".repeat(129), "bad\r\nheader"])(
    "requires a valid idempotency key for unsafe methods (%j)",
    async (key) => {
      const mock = mockFetch(json({}));
      const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });
      const options = { idempotencyKey: key } as unknown as { idempotencyKey: string };
      await expect(api.post("/items", {}, options)).rejects.toThrow(/idempotencyKey/);
      expect(mock.calls).toHaveLength(0);
    },
  );

  it("rejects a missing options object for unsafe methods", async () => {
    const api = createApiClient({ baseUrl: "/api", fetch: mockFetch().fetch });
    const del = api.delete as (path: string) => Promise<unknown>;
    await expect(del("/items/1")).rejects.toBeInstanceOf(TypeError);
  });

  it("returns undefined for empty success bodies", async () => {
    const mock = mockFetch(new Response("", { status: 200 }));
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });
    await expect(api.get("/x")).resolves.toBeUndefined();
  });

  it("raises INVALID_RESPONSE for a non-JSON success body without echoing it", async () => {
    const mock = mockFetch(
      new Response("<html>secret login page</html>", {
        status: 200,
        headers: { "Content-Type": "text/html", [CORRELATION_HEADER]: "corr-12345678" },
      }),
    );
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });
    const error = await caught(api.get("/x"));
    expect(isApiError(error)).toBe(true);
    const apiError = error as ApiError;
    expect(apiError.errorCode).toBe("INVALID_RESPONSE");
    expect(apiError.status).toBe(200);
    expect(apiError.correlationId).toBe("corr-12345678");
    expect(apiError.message).not.toContain("secret");
  });

  it("uses globalThis.fetch by default", async () => {
    const spy = vi.spyOn(globalThis, "fetch").mockResolvedValue(json({ ok: 1 }));
    try {
      const api = createApiClient({ baseUrl: "https://api.example.com" });
      await expect(api.get("/ping")).resolves.toEqual({ ok: 1 });
      expect(spy).toHaveBeenCalledOnce();
    } finally {
      spy.mockRestore();
    }
  });

  it("validates baseUrl", () => {
    expect(() => createApiClient({ baseUrl: undefined as unknown as string })).toThrow(TypeError);
  });
});

describe("createApiClient: errors", () => {
  it("parses the error envelope into ApiError", async () => {
    const mock = mockFetch(
      envelope(409, "CONFLICT", "Already exists.", {
        details: { field: "name" },
        correlation_id: "abc-12345678",
      }),
    );
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });
    const error = (await caught(api.post("/items", {}, { idempotencyKey: KEY }))) as ApiError;
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({
      name: "ApiError",
      status: 409,
      errorCode: "CONFLICT",
      message: "Already exists.",
      details: { field: "name" },
      correlationId: "abc-12345678",
    });
  });

  it("falls back to the correlation header and parses Retry-After", async () => {
    const mock = mockFetch(
      envelope(429, "RATE_LIMITED", "Slow down.", {}, { [CORRELATION_HEADER]: "hdr-12345678", "Retry-After": "7" }),
    );
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });
    const error = (await caught(api.get("/x"))) as ApiError;
    expect(error.correlationId).toBe("hdr-12345678");
    expect(error.retryAfterSeconds).toBe(7);
  });

  it("turns non-envelope bodies into generic HTTP_<status> errors without echoing the body", async () => {
    const mock = mockFetch(new Response("upstream stack trace at line 42", { status: 502 }));
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });
    const error = (await caught(api.get("/x"))) as ApiError;
    expect(error.errorCode).toBe("HTTP_502");
    expect(error.status).toBe(502);
    expect(error.message).toBe("Request failed (HTTP 502).");
    expect(error.message).not.toContain("stack");
    expect(error.details).toEqual({});
  });

  it("calls onUnauthorized for 401 and still throws", async () => {
    const onUnauthorized = vi.fn(() => {
      throw new Error("handler bug");
    });
    const mock = mockFetch(envelope(401, "UNAUTHORIZED", "Sign in."));
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch, onUnauthorized });
    const error = (await caught(api.get("/me"))) as ApiError;
    expect(error.status).toBe(401);
    expect(onUnauthorized).toHaveBeenCalledWith(error);
  });

  it("does not call onUnauthorized for 403", async () => {
    const onUnauthorized = vi.fn();
    const mock = mockFetch(envelope(403, "FORBIDDEN", "No."));
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch, onUnauthorized });
    await caught(api.get("/x"));
    expect(onUnauthorized).not.toHaveBeenCalled();
  });

  it("maps fetch TypeErrors to NETWORK_ERROR", async () => {
    const mock = mockFetch(new TypeError("Failed to fetch"));
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });
    const error = (await caught(api.get("/x"))) as ApiError;
    expect(error.errorCode).toBe("NETWORK_ERROR");
    expect(error.status).toBe(0);
    expect(error.cause).toBeInstanceOf(TypeError);
  });

  it("rethrows unknown fetch errors untouched", async () => {
    const boom = new RangeError("odd");
    const api = createApiClient({ baseUrl: "/api", fetch: mockFetch(boom).fetch });
    await expect(api.get("/x")).rejects.toBe(boom);
  });

  it("times out with TIMEOUT", async () => {
    vi.useFakeTimers();
    const api = createApiClient({ baseUrl: "/api", fetch: mockFetch(hangingReply()).fetch, timeoutMs: 50 });
    const pending = caught(api.get("/slow"));
    await vi.advanceTimersByTimeAsync(60);
    const error = (await pending) as ApiError;
    expect(error.errorCode).toBe("TIMEOUT");
    expect(error.status).toBe(0);
  });

  it("allows a per-request timeout override and timeoutMs: 0 to disable", async () => {
    vi.useFakeTimers();
    const mock = mockFetch(hangingReply(), json({ ok: true }));
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch, timeoutMs: 0 });
    const pending = caught(api.get("/slow", { timeoutMs: 10 }));
    await vi.advanceTimersByTimeAsync(20);
    expect(((await pending) as ApiError).errorCode).toBe("TIMEOUT");
    await expect(api.get("/fast")).resolves.toEqual({ ok: true });
  });

  it.each([Number.NaN, -1, 0.5, 2_147_483_648, Number.POSITIVE_INFINITY, "100"])(
    "rejects client timeoutMs %j at creation",
    (timeoutMs) => {
      expect(() => createApiClient({ baseUrl: "/api", timeoutMs: timeoutMs as number })).toThrow(RangeError);
    },
  );

  it("accepts timeoutMs at the bounds", () => {
    for (const timeoutMs of [0, 1, 2_147_483_647]) {
      expect(() => createApiClient({ baseUrl: "/api", timeoutMs })).not.toThrow();
    }
  });

  it.each([Number.NaN, -5, 2_147_483_648])("rejects a per-request timeoutMs of %j before fetching", async (timeoutMs) => {
    const mock = mockFetch(json({}));
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });
    await expect(api.get("/x", { timeoutMs })).rejects.toBeInstanceOf(RangeError);
    expect(mock.calls).toHaveLength(0);
  });

  it("rethrows the caller's abort reason instead of wrapping it", async () => {
    const controller = new AbortController();
    const api = createApiClient({ baseUrl: "/api", fetch: mockFetch(hangingReply()).fetch });
    const pending = caught(api.get("/slow", { signal: controller.signal }));
    const reason = new DOMException("user navigated", "AbortError");
    controller.abort(reason);
    expect(await pending).toBe(reason);
  });

  it("rejects immediately when the signal is already aborted", async () => {
    const mock = mockFetch(json({}));
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });
    const controller = new AbortController();
    controller.abort(new Error("gone"));
    await expect(api.get("/x", { signal: controller.signal })).rejects.toThrow("gone");
    expect(mock.calls).toHaveLength(0);
  });
});

describe("createApiClient: download", () => {
  it("returns the blob, a sanitized filename and the content type", async () => {
    const mock = mockFetch(
      new Response("a,b\r\n1,2", {
        headers: {
          "Content-Type": "text/csv",
          "Content-Disposition": "attachment; filename=\"fallback.csv\"; filename*=UTF-8''..%2F..%2Freport%20%C3%A9.csv",
        },
      }),
    );
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });
    const result = await api.download("/exports/1");
    expect(result.filename).toBe("report é.csv");
    expect(result.contentType).toBe("text/csv");
    expect(await result.blob.text()).toBe("a,b\r\n1,2");
    expect(mock.headers().get("Accept")).toBe("*/*");
    expect(mock.calls[0]!.init.method).toBe("GET");
  });

  it("uses the fallback filename when the header is missing or unusable", async () => {
    const mock = mockFetch(new Response("x"), new Response("x", { headers: { "Content-Disposition": "inline" } }));
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });
    expect((await api.download("/a", { fallbackFilename: "../data.bin" })).filename).toBe("data.bin");
    expect((await api.download("/b")).filename).toBe("download");
  });

  it("supports POST downloads with an idempotency key", async () => {
    const mock = mockFetch(new Response("x"));
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });
    await api.download("/exports", { method: "POST", body: { range: "all" }, idempotencyKey: KEY });
    expect(mock.calls[0]!.init.method).toBe("POST");
    expect(mock.calls[0]!.init.body).toBe('{"range":"all"}');
    expect(mock.headers().get(IDEMPOTENCY_HEADER)).toBe(KEY);
  });

  it("rejects POST downloads without a key", async () => {
    const api = createApiClient({ baseUrl: "/api", fetch: mockFetch().fetch });
    const options = { method: "POST" } as unknown as { method: "POST"; idempotencyKey: string };
    await expect(api.download("/exports", options)).rejects.toBeInstanceOf(TypeError);
  });

  it("raises ApiError for failed downloads", async () => {
    const api = createApiClient({
      baseUrl: "/api",
      fetch: mockFetch(envelope(404, "NOT_FOUND", "Missing.")).fetch,
    });
    const error = (await caught(api.download("/exports/9"))) as ApiError;
    expect(error.errorCode).toBe("NOT_FOUND");
  });
});

describe("createApiClient + withIdempotency", () => {
  it("reuses one key across retries of the same logical submit", async () => {
    const mock = mockFetch(
      new TypeError("connection reset"),
      envelope(503, "SERVICE_UNAVAILABLE", "Try again."),
      json({ id: "1" }, { status: 201 }),
    );
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });
    const result = await withIdempotency(
      (key) => api.post<{ id: string }>("/items", { name: "n" }, { idempotencyKey: key }),
      { retryDelayMs: () => 0 },
    );
    expect(result).toEqual({ id: "1" });
    const keys = mock.calls.map((_, i) => mock.headers(i).get(IDEMPOTENCY_HEADER));
    expect(keys).toHaveLength(3);
    expect(new Set(keys).size).toBe(1);
    expect(keys[0]).toMatch(/^[0-9a-f-]{36}$/);
  });

  it("uses a different key for a separate logical submit", async () => {
    const mock = mockFetch(json({}), json({}));
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch });
    await withIdempotency((key) => api.post("/items", {}, { idempotencyKey: key }));
    await withIdempotency((key) => api.post("/items", {}, { idempotencyKey: key }));
    expect(mock.headers(0).get(IDEMPOTENCY_HEADER)).not.toBe(mock.headers(1).get(IDEMPOTENCY_HEADER));
  });
});

describe("createApiClient: refreshSession & stream", () => {
  it("deduplicates concurrent 401 refreshes, retries with the same idempotency key, and skips onUnauthorized", async () => {
    let calls = 0;
    let headersVersion = 1;
    const onUnauthorized = vi.fn();
    const refreshSession = vi.fn(async () => {
      await Promise.resolve();
      headersVersion = 2;
      return true;
    });
    const fetchMock: FetchLike = async (_url, init) => {
      calls += 1;
      const version = new Headers(init.headers).get("X-Session-Gen");
      if (version !== "2") {
        return envelope(401, "UNAUTHORIZED", "Expired.");
      }
      return json({ ok: true, id: calls });
    };

    const api = createApiClient({
      baseUrl: "/api",
      fetch: fetchMock,
      headers: () => ({ "X-Session-Gen": String(headersVersion) }),
      refreshSession,
      onUnauthorized,
    });

    const [a, b] = await Promise.all([
      api.get<{ ok: boolean }>("/one"),
      api.post<{ ok: boolean }>("/two", { x: 1 }, { idempotencyKey: KEY }),
    ]);

    expect(a.ok).toBe(true);
    expect(b.ok).toBe(true);
    expect(refreshSession).toHaveBeenCalledTimes(1);
    expect(onUnauthorized).not.toHaveBeenCalled();
  });

  it("reuses the original idempotencyKey when retrying after refresh", async () => {
    const mock = mockFetch(envelope(401, "UNAUTHORIZED", "Expired."), json({ saved: true }));
    const refreshSession = vi.fn(async () => true);
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch, refreshSession });
    await expect(api.post("/items", { a: 1 }, { idempotencyKey: KEY })).resolves.toEqual({ saved: true });
    expect(mock.headers(0).get(IDEMPOTENCY_HEADER)).toBe(KEY);
    expect(mock.headers(1).get(IDEMPOTENCY_HEADER)).toBe(KEY);
  });

  it("calls onUnauthorized when refresh fails, throws, is skipped, or retry still returns 401", async () => {
    const onUnauthorized = vi.fn();
    const failingRefresh = vi.fn(async () => {
      throw new Error("network down");
    });
    const mock = mockFetch(
      envelope(401, "UNAUTHORIZED", "Expired."),
      envelope(401, "UNAUTHORIZED", "Expired."),
      envelope(401, "UNAUTHORIZED", "Still expired."),
    );

    const api = createApiClient({
      baseUrl: "/api",
      fetch: mock.fetch,
      refreshSession: failingRefresh,
      onUnauthorized,
    });

    await expect(caught(api.get("/me"))).resolves.toMatchObject({ status: 401 });
    await expect(caught(api.get("/me", { skipAuthRefresh: true }))).resolves.toMatchObject({ status: 401 });
    expect(failingRefresh).toHaveBeenCalledTimes(1);
    expect(onUnauthorized).toHaveBeenCalledTimes(2);

    const always401 = createApiClient({
      baseUrl: "/api",
      fetch: mockFetch(envelope(401, "UNAUTHORIZED", "a"), envelope(401, "UNAUTHORIZED", "b")).fetch,
      refreshSession: async () => true,
      onUnauthorized,
    });
    await expect(caught(always401.get("/me"))).resolves.toMatchObject({ status: 401, message: "b" });
    expect(onUnauthorized).toHaveBeenCalledTimes(3);
  });

  it("streams SSE responses on GET and POST and clears the connect timeout after headers arrive", async () => {
    vi.useFakeTimers();
    const streamBody = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new TextEncoder().encode("data: hello\n\n"));
        setTimeout(() => {
          controller.enqueue(new TextEncoder().encode("data: [DONE]\n\n"));
          controller.close();
        }, 200);
      },
    });
    const mock = mockFetch(
      new Response(streamBody, { status: 200, headers: { "Content-Type": "text/event-stream" } }),
      envelope(503, "UNAVAILABLE", "Down."),
    );
    const api = createApiClient({ baseUrl: "/api", fetch: mock.fetch, timeoutMs: 50 });

    const res = await api.stream("/ai/chat/stream", {
      method: "POST",
      body: { prompt: "hi" },
      idempotencyKey: KEY,
    });
    expect(mock.calls[0]!.init.method).toBe("POST");
    expect(mock.headers(0).get("Accept")).toBe("text/event-stream");
    expect(mock.headers(0).get(IDEMPOTENCY_HEADER)).toBe(KEY);

    await vi.advanceTimersByTimeAsync(250);
    const text = await res.text();
    expect(text).toContain("data: [DONE]");

    const err = (await caught(api.stream("/ai/events"))) as ApiError;
    expect(err.errorCode).toBe("UNAVAILABLE");
  });

  it("links user abort signal into stream response signal after headers arrive", async () => {
    const controller = new AbortController();
    let seenSignal: AbortSignal | undefined;
    const api = createApiClient({
      baseUrl: "/api",
      fetch: async (_url, init) => {
        seenSignal = init.signal ?? undefined;
        return new Response("data: x\n\n", { status: 200 });
      },
    });
    await api.stream("/events", { signal: controller.signal });
    expect(seenSignal?.aborted).toBe(false);
    controller.abort("done");
    expect(seenSignal?.aborted).toBe(true);
  });
});
