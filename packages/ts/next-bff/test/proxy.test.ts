import { afterEach, describe, expect, it, vi } from "vitest";

import {
  buildUpstreamUrl,
  createBffProxy,
  createBffRouteHandlers,
  encodePathSegments,
  isValidCorrelationId,
  type BffProxyOptions,
} from "../src/index.js";
import {
  APP_ORIGIN,
  SESSION_COOKIE,
  UPSTREAM_ORIGIN,
  bffRequest,
  envelope,
  fakeFetch,
  overrideRequest,
  randomBytes,
  randomIdempotencyKey,
  randomSecret,
  sameOriginHeaders,
  type RequestOptions,
} from "./helpers.js";

function setup(respond?: Parameters<typeof fakeFetch>[0], options: Partial<BffProxyOptions> = {}) {
  const fake = fakeFetch(respond);
  const proxy = createBffProxy({
    upstreamOrigin: UPSTREAM_ORIGIN,
    sessionCookie: SESSION_COOKIE,
    fetch: fake.fetch,
    ...options,
  });
  const call = (segments: unknown[], opts: RequestOptions = {}) =>
    proxy(bffRequest(segments.map(String).join("/"), opts), { path: segments as string[] });
  return { ...fake, proxy, call };
}

afterEach(() => {
  vi.unstubAllEnvs();
});

describe("createBffProxy configuration", () => {
  const base = { upstreamOrigin: UPSTREAM_ORIGIN, sessionCookie: SESSION_COOKIE };

  it.each([
    ["not a url", "upstreamOrigin"],
    ["ftp://api.example.internal", "upstreamOrigin"],
    ["http://user:pw@api.example.internal", "upstreamOrigin"],
    ["http://api.example.internal/api", "upstreamOrigin"],
    ["http://api.example.internal/?x=1", "upstreamOrigin"],
    ["http://api.example.internal/#x", "upstreamOrigin"],
  ])("rejects upstreamOrigin %s", (upstreamOrigin) => {
    expect(() => createBffProxy({ ...base, upstreamOrigin })).toThrow(TypeError);
  });

  it.each(["api/v1", "/api/../v1", "/api/./v1", "/api/v1/", "/", "", "/api v1", "/api%2fv1"])(
    "rejects upstreamPrefix %j",
    (upstreamPrefix) => {
      expect(() => createBffProxy({ ...base, upstreamPrefix })).toThrow(TypeError);
    },
  );

  it("rejects bad allowPrefixes and mountPath entries", () => {
    expect(() => createBffProxy({ ...base, allowPrefixes: ["items"] })).toThrow(TypeError);
    expect(() => createBffProxy({ ...base, allowPrefixes: ["/../admin"] })).toThrow(TypeError);
    expect(() => createBffProxy({ ...base, mountPath: "api/proxy" })).toThrow(TypeError);
  });

  it("rejects bad numeric limits and content types", () => {
    expect(() => createBffProxy({ ...base, maxBodyBytes: -1 })).toThrow(RangeError);
    expect(() => createBffProxy({ ...base, maxBodyBytes: 1.5 })).toThrow(RangeError);
    expect(() => createBffProxy({ ...base, timeoutMs: 0 })).toThrow(RangeError);
    expect(() => createBffProxy({ ...base, timeoutMs: Number.NaN })).toThrow(RangeError);
    expect(() => createBffProxy({ ...base, timeoutMs: 0.5 })).toThrow(RangeError);
    expect(() => createBffProxy({ ...base, timeoutMs: 2_147_483_648 })).toThrow(RangeError);
    expect(() => createBffProxy({ ...base, timeoutMs: Number.POSITIVE_INFINITY })).toThrow(RangeError);
    expect(() => createBffProxy({ ...base, timeoutMs: 2_147_483_647 })).not.toThrow();
    expect(() => createBffProxy({ ...base, timeoutMs: 1 })).not.toThrow();
    expect(() => createBffProxy({ ...base, allowedContentTypes: ["json"] })).toThrow(TypeError);
    expect(() => createBffProxy({ ...base, trustedOrigins: ["javascript:alert(1)"] })).toThrow(TypeError);
  });

  it("normalizes a trailing slash on the upstream origin", async () => {
    const fake = fakeFetch();
    const proxy = createBffProxy({ ...base, upstreamOrigin: `${UPSTREAM_ORIGIN}/`, fetch: fake.fetch });
    await proxy(bffRequest("items"), { path: ["items"] });
    expect(fake.calls[0]?.url.href).toBe(`${UPSTREAM_ORIGIN}/api/v1/items`);
  });

  it("uses globalThis.fetch lazily when no fetch is injected", async () => {
    const fake = fakeFetch();
    vi.stubGlobal("fetch", fake.fetch);
    try {
      const proxy = createBffProxy(base);
      const res = await proxy(bffRequest("items"), { path: ["items"] });
      expect(res.status).toBe(200);
      expect(fake.calls).toHaveLength(1);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe("path handling", () => {
  it.each<[string, unknown[]]>([
    ["dot", ["."]],
    ["dot-dot", [".."]],
    ["dot-dot after a segment", ["items", ".."]],
    ["empty segment", ["items", ""]],
    ["no segments", []],
    ["slash", ["a/b"]],
    ["backslash", ["a\\b"]],
    ["encoded slash lower", ["a%2fb"]],
    ["encoded slash upper", ["a%2Fb"]],
    ["encoded backslash lower", ["a%5cb"]],
    ["encoded backslash upper", ["a%5Cb"]],
    ["encoded dot-dot lower", ["%2e%2e"]],
    ["encoded dot-dot upper", ["%2E%2E"]],
    ["encoded dot-dot mixed", ["%2e."]],
    ["encoded single dot", ["%2e"]],
    ["double-encoded dot-dot", ["%252e%252e"]],
    ["double-encoded slash", ["a%252fb"]],
    ["triple-encoded slash", ["a%25252Fb"]],
    ["5x-encoded slash", ["a%252525252Fb"]],
    ["5x-encoded dot-dot", ["%252525252e%252525252e"]],
    ["still encoded after the decode budget", ["x%2525252541"]],
    ["NUL", ["a\u0000b"]],
    ["newline", ["a\nb"]],
    ["carriage return", ["a\rb"]],
    ["tab", ["a\tb"]],
    ["DEL", ["a\u007fb"]],
    ["C1 control", ["a\u0085b"]],
    ["encoded NUL", ["a%00b"]],
    ["encoded newline", ["a%0Ab"]],
    ["malformed percent", ["a%zzb"]],
    ["literal percent (ambiguous)", ["100%"]],
    ["non-string segment", [42]],
    ["oversized segment", ["a".repeat(1025)]],
    ["too many segments", Array.from({ length: 65 }, () => "a")],
  ])("rejects %s with 404 and never calls upstream", async (_label, segments) => {
    const { call, calls } = setup();
    const res = await call(segments);
    expect(res.status).toBe(404);
    expect((await envelope(res)).error.error_code).toBe("NOT_FOUND");
    expect(calls).toHaveLength(0);
  });

  it("rejects a non-array path param", async () => {
    const { proxy, calls } = setup();
    const res = await proxy(bffRequest("items"), { path: "items" as unknown as string[] });
    expect(res.status).toBe(404);
    expect(calls).toHaveLength(0);
  });

  it("percent-encodes each segment", async () => {
    const { call, calls } = setup();
    await call(["items", "a b", "caf\u00e9", "x?y#z", "a%41", "~._-"]);
    expect(calls[0]?.url.pathname).toBe("/api/v1/items/a%20b/caf%C3%A9/x%3Fy%23z/a%2541/~._-");
    expect(calls[0]?.url.origin).toBe(UPSTREAM_ORIGIN);
  });

  it("confines requests to a custom upstreamPrefix", async () => {
    const { call, calls } = setup(undefined, { upstreamPrefix: "/internal/v2" });
    await call(["things"]);
    expect(calls[0]?.url.pathname).toBe("/internal/v2/things");
  });

  it("enforces allowPrefixes on segment boundaries", async () => {
    const { call, calls } = setup(undefined, { allowPrefixes: ["/items", "/reports/daily"] });
    expect((await call(["items"])).status).toBe(200);
    expect((await call(["items", "1"])).status).toBe(200);
    expect((await call(["reports", "daily", "x"])).status).toBe(200);
    expect((await call(["itemsx"])).status).toBe(404);
    expect((await call(["reports"])).status).toBe(404);
    expect((await call(["admin"])).status).toBe(404);
    expect(calls.map((c) => c.url.pathname)).toEqual([
      "/api/v1/items",
      "/api/v1/items/1",
      "/api/v1/reports/daily/x",
    ]);
  });

  it("preserves repeated query keys and their order", async () => {
    const { call, calls } = setup();
    await call(["items"], { query: "?tag=a&tag=b&q=x%20y&tag=c&empty=" });
    const url = calls[0]?.url as URL;
    expect(url.searchParams.getAll("tag")).toEqual(["a", "b", "c"]);
    expect(url.searchParams.get("q")).toBe("x y");
    expect(url.searchParams.get("empty")).toBe("");
    expect(url.search).toBe("?tag=a&tag=b&q=x%20y&tag=c&empty=");
  });

  it("answers 414 for overlong URLs", async () => {
    const { call, calls } = setup();
    const res = await call(["items"], { query: `?q=${"a".repeat(9000)}` });
    expect(res.status).toBe(414);
    expect(calls).toHaveLength(0);
  });

  it("answers 400 when the params promise rejects", async () => {
    const { proxy, calls } = setup();
    const res = await proxy(bffRequest("items"), Promise.reject(new Error("boom")));
    expect(res.status).toBe(400);
    expect((await envelope(res)).error.error_code).toBe("INVALID_PATH");
    expect(calls).toHaveLength(0);
  });
});

describe("encodePathSegments / buildUpstreamUrl", () => {
  it("returns encoded segments or null", () => {
    expect(encodePathSegments(["a", "b c"])).toEqual(["a", "b%20c"]);
    expect(encodePathSegments(["..", "x"])).toBeNull();
  });

  it("accepts up to four further encoding layers and fails closed beyond them", () => {
    expect(encodePathSegments(["x%25252541"])).toEqual(["x%2525252541"]);
    expect(encodePathSegments(["x%2525252541"])).toBeNull();
  });

  it("builds a URL confined to the prefix", () => {
    const url = buildUpstreamUrl(UPSTREAM_ORIGIN, "/api/v1", ["items"], "?a=1&a=2");
    expect(url?.href).toBe(`${UPSTREAM_ORIGIN}/api/v1/items?a=1&a=2`);
    expect(buildUpstreamUrl(UPSTREAM_ORIGIN, "/api/v1", ["%2e%2e", "admin"], "")).toBeNull();
    expect(buildUpstreamUrl(UPSTREAM_ORIGIN, "/api/v1", ["items"], "", ["/reports"])).toBeNull();
  });
});

describe("session and request headers", () => {
  it("rejects requests without a session cookie with 401", async () => {
    const { call, calls } = setup();
    const res = await call(["items"], { token: null });
    expect(res.status).toBe(401);
    expect((await envelope(res)).error.error_code).toBe("UNAUTHORIZED");
    expect(calls).toHaveLength(0);
  });

  it("ignores a session cookie stored under another name", async () => {
    const { call, calls } = setup();
    const res = await call(["items"], { token: null, headers: { cookie: "session=abc; other=1" } });
    expect(res.status).toBe(401);
    expect(calls).toHaveLength(0);
  });

  it("can forward anonymous requests when requireSession is false", async () => {
    const { call, calls } = setup(undefined, { requireSession: false });
    const res = await call(["items"], { token: null });
    expect(res.status).toBe(200);
    expect(calls[0]?.headers.has("authorization")).toBe(false);
  });

  it("forwards only safe request headers plus the bearer token from the cookie", async () => {
    const { call, calls } = setup();
    const token = randomSecret(16);
    await call(["items"], {
      token: null,
      headers: {
        cookie: `theme=dark; ${SESSION_COOKIE}=${token}; tracking=1`,
        authorization: "Bearer attacker-supplied",
        accept: "application/json",
        "accept-language": "en",
        "if-none-match": '"v1"',
        "if-match": '"v0"',
        "x-forwarded-for": "192.0.2.10",
        "x-forwarded-host": "evil.example.com",
        "x-real-ip": "192.0.2.11",
        "x-custom": "1",
        "proxy-authorization": "Basic x",
        "accept-encoding": "gzip",
      },
    });
    const headers = calls[0]?.headers as Headers;
    expect(headers.get("authorization")).toBe(`Bearer ${token}`);
    expect(headers.get("accept")).toBe("application/json");
    expect(headers.get("accept-language")).toBe("en");
    expect(headers.get("if-none-match")).toBe('"v1"');
    expect(headers.get("if-match")).toBe('"v0"');
    expect(headers.get("x-correlation-id")).toMatch(/^[0-9a-f-]{36}$/);
    const names = [...headers.keys()].sort();
    expect(names).toEqual(
      ["accept", "accept-language", "authorization", "if-match", "if-none-match", "x-correlation-id"].sort(),
    );
    expect(headers.has("cookie")).toBe(false);
  });

  it("uses manual redirects and no-store caching upstream", async () => {
    const { call, calls } = setup();
    await call(["items"]);
    expect(calls[0]?.init.redirect).toBe("manual");
    expect(calls[0]?.init.cache).toBe("no-store");
    expect(calls[0]?.init.signal).toBeInstanceOf(AbortSignal);
  });

  it("reuses a well-formed incoming correlation id and replaces a malformed one", async () => {
    const { call, calls } = setup();
    await call(["items"], { headers: { "x-correlation-id": "req-123.abc_x" } });
    expect(calls[0]?.headers.get("x-correlation-id")).toBe("req-123.abc_x");
    await call(["items"], { headers: { "x-correlation-id": "bad id with spaces" } });
    expect(calls[1]?.headers.get("x-correlation-id")).not.toBe("bad id with spaces");
  });

  it.each(["short", "req-123:abc", "x".repeat(129), ""])(
    "applies the backend correlation id pattern and replaces %j",
    async (incoming) => {
      const { call, calls } = setup();
      await call(["items"], { headers: { "x-correlation-id": incoming } });
      const sent = calls[0]?.headers.get("x-correlation-id");
      expect(sent).not.toBe(incoming);
      expect(sent).toMatch(/^[A-Za-z0-9._-]{8,128}$/);
    },
  );

  it("accepts correlation ids at the pattern bounds", () => {
    expect(isValidCorrelationId("a".repeat(8))).toBe(true);
    expect(isValidCorrelationId("a".repeat(128))).toBe(true);
    expect(isValidCorrelationId("a".repeat(7))).toBe(false);
    expect(isValidCorrelationId("abc:defgh")).toBe(false);
  });

  it.each(["OPTIONS", "TRACE", "CONNECT", "PROPFIND"])("answers 405 for %s", async (method) => {
    const { proxy, calls } = setup();
    const res = await proxy(overrideRequest(bffRequest("items"), { method }), { path: ["items"] });
    expect(res.status).toBe(405);
    expect(res.headers.get("allow")).toBe("GET, HEAD, POST, PUT, PATCH, DELETE");
    expect(calls).toHaveLength(0);
  });
});

describe("unsafe methods", () => {
  const json = JSON.stringify({ name: "acme" });

  it("forwards a same-origin JSON POST with its Idempotency-Key verbatim", async () => {
    const { call, calls } = setup(() => new Response('{"id":1}', { status: 201 }));
    const key = randomIdempotencyKey();
    const res = await call(["items"], { method: "POST", body: json, headers: sameOriginHeaders({ "idempotency-key": key }) });
    expect(res.status).toBe(201);
    expect(calls[0]?.init.method).toBe("POST");
    expect(calls[0]?.headers.get("idempotency-key")).toBe(key);
    expect(calls[0]?.headers.get("content-type")).toBe("application/json");
    expect(new TextDecoder().decode(calls[0]?.body ?? new Uint8Array())).toBe(json);
  });

  it.each(["POST", "PUT", "PATCH", "DELETE"])("requires an Idempotency-Key on %s and never generates one", async (method) => {
    const { call, calls } = setup();
    const headers = sameOriginHeaders();
    delete headers["idempotency-key"];
    const res = await call(["items", "1"], { method, body: json, headers });
    expect(res.status).toBe(400);
    expect((await envelope(res)).error.error_code).toBe("IDEMPOTENCY_KEY_REQUIRED");
    expect(calls).toHaveLength(0);
  });

  it("rejects a malformed Idempotency-Key", async () => {
    const { call, calls } = setup();
    for (const key of ["short", "has space here", "x".repeat(129), "semi;colon-key"]) {
      const res = await call(["items"], { method: "POST", body: json, headers: sameOriginHeaders({ "idempotency-key": key }) });
      expect(res.status).toBe(400);
      expect((await envelope(res)).error.error_code).toBe("INVALID_IDEMPOTENCY_KEY");
    }
    expect(calls).toHaveLength(0);
  });

  it("does not invent a key when requireIdempotencyKey is false", async () => {
    const { call, calls } = setup(undefined, { requireIdempotencyKey: false });
    const headers = sameOriginHeaders();
    delete headers["idempotency-key"];
    const res = await call(["items"], { method: "POST", body: json, headers });
    expect(res.status).toBe(200);
    expect(calls[0]?.headers.has("idempotency-key")).toBe(false);
  });

  it.each(["text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x", "application/jsonp"])(
    "rejects content type %s with 415",
    async (contentType) => {
      const { call, calls } = setup();
      const res = await call(["items"], { method: "POST", body: json, headers: sameOriginHeaders({ "content-type": contentType }) });
      expect(res.status).toBe(415);
      expect((await envelope(res)).error.error_code).toBe("UNSUPPORTED_MEDIA_TYPE");
      expect(calls).toHaveLength(0);
    },
  );

  it("accepts media-type parameters and case differences", async () => {
    const { call, calls } = setup();
    const res = await call(["items"], {
      method: "POST",
      body: json,
      headers: sameOriginHeaders({ "content-type": "Application/JSON; charset=utf-8" }),
    });
    expect(res.status).toBe(200);
    expect(calls).toHaveLength(1);
  });

  it("honours a custom allowedContentTypes list", async () => {
    const { call } = setup(undefined, { allowedContentTypes: ["application/json", "multipart/form-data"] });
    const res = await call(["files"], {
      method: "POST",
      body: "--x--",
      headers: sameOriginHeaders({ "content-type": "multipart/form-data; boundary=x" }),
    });
    expect(res.status).toBe(200);
  });

  it("rejects a non-empty body without Content-Type", async () => {
    const { call, calls } = setup();
    const headers = sameOriginHeaders();
    delete headers["content-type"];
    const res = await call(["items"], { method: "POST", body: new TextEncoder().encode(json), headers });
    expect(res.status).toBe(415);
    expect(calls).toHaveLength(0);
  });

  it("forwards a bodyless DELETE without a body", async () => {
    const { call, calls } = setup(() => new Response(null, { status: 204 }));
    const headers = sameOriginHeaders();
    delete headers["content-type"];
    const res = await call(["items", "1"], { method: "DELETE", headers });
    expect(res.status).toBe(204);
    expect(calls[0]?.init.body).toBeUndefined();
  });

  describe("same-origin enforcement", () => {
    it.each<[string, Record<string, string>]>([
      ["Sec-Fetch-Site cross-site", { "sec-fetch-site": "cross-site", origin: "https://evil.example.com" }],
      ["Sec-Fetch-Site same-site", { "sec-fetch-site": "same-site", origin: "https://other.example.com" }],
      ["Sec-Fetch-Site cross-site even with own Origin", { "sec-fetch-site": "cross-site", origin: APP_ORIGIN }],
      ["foreign Origin", { origin: "https://evil.example.com" }],
      ["null Origin", { origin: "null" }],
      ["foreign Referer", { referer: "https://evil.example.com/page" }],
      ["no signal at all", {}],
    ])("rejects %s with 403", async (_label, signal) => {
      const { call, calls } = setup();
      const res = await call(["items"], {
        method: "POST",
        body: json,
        headers: { "content-type": "application/json", "idempotency-key": randomIdempotencyKey(), ...signal },
      });
      expect(res.status).toBe(403);
      expect((await envelope(res)).error.error_code).toBe("CSRF_REJECTED");
      expect(calls).toHaveLength(0);
    });

    it.each<[string, Record<string, string>]>([
      ["Sec-Fetch-Site same-origin", { "sec-fetch-site": "same-origin" }],
      ["own Origin", { origin: APP_ORIGIN }],
      ["own Referer", { referer: `${APP_ORIGIN}/dashboard` }],
    ])("accepts %s", async (_label, signal) => {
      const { call, calls } = setup();
      const res = await call(["items"], {
        method: "POST",
        body: json,
        headers: { "content-type": "application/json", "idempotency-key": randomIdempotencyKey(), ...signal },
      });
      expect(res.status).toBe(200);
      expect(calls).toHaveLength(1);
    });

    it("accepts a configured trusted origin", async () => {
      const { call } = setup(undefined, { trustedOrigins: ["https://www.example.com"] });
      const res = await call(["items"], {
        method: "POST",
        body: json,
        headers: {
          "content-type": "application/json",
          "idempotency-key": randomIdempotencyKey(),
          "sec-fetch-site": "same-site",
          origin: "https://www.example.com",
        },
      });
      expect(res.status).toBe(200);
    });

    it("does not apply the check to safe methods", async () => {
      const { call } = setup();
      const res = await call(["items"], { headers: { "sec-fetch-site": "cross-site" } });
      expect(res.status).toBe(200);
    });
  });
});

describe("body limit", () => {
  const multibyte = "\u00e9"; // 2 bytes in UTF-8

  it("counts bytes, not characters", async () => {
    const { call, calls } = setup(undefined, { maxBodyBytes: 10 });
    const ok = await call(["items"], { method: "POST", body: multibyte.repeat(5), headers: sameOriginHeaders() });
    expect(ok.status).toBe(200);
    expect(calls[0]?.body?.byteLength).toBe(10);

    const tooLarge = await call(["items"], { method: "POST", body: multibyte.repeat(6), headers: sameOriginHeaders() });
    expect(tooLarge.status).toBe(413);
    const body = await envelope(tooLarge);
    expect(body.error.error_code).toBe("PAYLOAD_TOO_LARGE");
    expect(body.error.details).toBeNull();
    expect(tooLarge.headers.get("cache-control")).toBe("no-store");
    expect(calls).toHaveLength(1);
  });

  it("enforces the default 1 MiB limit on streamed bodies without Content-Length", async () => {
    const { call, calls } = setup();
    let pulled = 0;
    const chunk = new Uint8Array(64 * 1024);
    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        pulled += 1;
        if (pulled > 100) controller.close();
        else controller.enqueue(chunk);
      },
    });
    const res = await call(["items"], { method: "POST", body: stream, headers: sameOriginHeaders() });
    expect(res.status).toBe(413);
    expect(pulled).toBeLessThan(100);
    expect(calls).toHaveLength(0);
  });

  it("accepts a body exactly at the limit", async () => {
    const { call, calls } = setup(undefined, { maxBodyBytes: 1_048_576 });
    const res = await call(["items"], { method: "POST", body: randomBytes(1_048_576), headers: sameOriginHeaders() });
    expect(res.status).toBe(200);
    expect(calls[0]?.body?.byteLength).toBe(1_048_576);
  });

  it("rejects an oversized declared Content-Length before reading", async () => {
    const { proxy, calls } = setup(undefined, { maxBodyBytes: 4 });
    const request = bffRequest("items", { method: "POST", body: "{}", headers: sameOriginHeaders() });
    const headers = new Headers(request.headers);
    headers.set("content-length", "999999");
    const res = await proxy(overrideRequest(request, { headers }), { path: ["items"] });
    expect(res.status).toBe(413);
    expect(calls).toHaveLength(0);
  });

  it("answers 400 when the request body stream errors", async () => {
    const { call, calls } = setup();
    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        controller.error(new Error("client went away"));
      },
    });
    const res = await call(["items"], { method: "POST", body: stream, headers: sameOriginHeaders() });
    expect(res.status).toBe(400);
    const body = await envelope(res);
    expect(body.error.error_code).toBe("INVALID_BODY");
    expect(JSON.stringify(body)).not.toContain("client went away");
    expect(calls).toHaveLength(0);
  });

  it("allows maxBodyBytes 0 for bodyless APIs", async () => {
    const { call } = setup(undefined, { maxBodyBytes: 0 });
    const res = await call(["items"], { method: "POST", body: "x", headers: sameOriginHeaders() });
    expect(res.status).toBe(413);
  });
});

describe("upstream responses", () => {
  it.each([200, 201, 202, 400, 404, 409, 422, 429, 500, 503])("passes status %i through with its body", async (status) => {
    const { call } = setup(() => new Response(`{"status":${status}}`, { status, headers: { "content-type": "application/json" } }));
    const res = await call(["items"]);
    expect(res.status).toBe(status);
    expect(await res.json()).toEqual({ status });
  });

  it.each([204, 304])("passes status %i through with a null body", async (status) => {
    const { call } = setup(() => new Response(null, { status, headers: { etag: '"v2"' } }));
    const res = await call(["items"], { headers: { "if-none-match": '"v2"' } });
    expect(res.status).toBe(status);
    expect(res.body).toBeNull();
    expect(res.headers.get("etag")).toBe('"v2"');
  });

  it("returns a null body for HEAD", async () => {
    const { call, calls } = setup(() => new Response("ignored", { headers: { "content-type": "text/plain" } }));
    const res = await call(["items"], { method: "HEAD" });
    expect(res.status).toBe(200);
    expect(res.body).toBeNull();
    expect(calls[0]?.init.method).toBe("HEAD");
  });

  it("forwards only safe response headers", async () => {
    const upstreamHeaders = new Headers({
      "content-type": "application/pdf",
      "content-disposition": 'attachment; filename="report.pdf"',
      etag: '"abc"',
      "retry-after": "30",
      "x-correlation-id": "upstream-corr-1",
      "cache-control": "private, max-age=60",
      location: "/elsewhere",
      server: "internal-server/1.2",
      "x-powered-by": "framework",
      "www-authenticate": "Bearer",
      "access-control-allow-origin": "*",
      "content-security-policy": "script-src *",
      "strict-transport-security": "max-age=0",
      "x-internal-host": "db.example.internal",
    });
    upstreamHeaders.append("set-cookie", "upstream=1; Path=/");
    const { call } = setup(() => new Response("%PDF", { status: 200, headers: upstreamHeaders }));
    const res = await call(["reports", "1"]);
    expect(Object.fromEntries(res.headers)).toEqual({
      "content-type": "application/pdf",
      "content-disposition": 'attachment; filename="report.pdf"',
      etag: '"abc"',
      "retry-after": "30",
      "x-correlation-id": "upstream-corr-1",
      "cache-control": "private, max-age=60",
      location: "/elsewhere",
      vary: "Cookie",
      "x-content-type-options": "nosniff",
      "content-security-policy": "default-src 'none'; frame-ancestors 'none'; sandbox",
    });
    expect(res.headers.getSetCookie()).toEqual([]);
  });

  it.each([
    ["public, max-age=60", "private, max-age=60"],
    ["public, s-maxage=600, max-age=60", "private, max-age=60"],
    ["max-age=60, proxy-revalidate", "private, max-age=60"],
    ['private="set-cookie", max-age=60', "private, max-age=60"],
    ["no-cache", "private, no-cache"],
    ["public, no-store", "no-store"],
    ["private, max-age=0", "private, max-age=0"],
    ['private="Set-Cookie, X-Foo", max-age=60', "private, max-age=60"],
    ['no-cache="Set-Cookie, X-Foo", max-age=60', 'private, no-cache="Set-Cookie, X-Foo", max-age=60'],
    ['no-cache="a\\", public", max-age=60', 'private, no-cache="a\\", public", max-age=60'],
    ['max-age=60, no-cache="Set-Cookie, public', "no-store"],
  ])("makes session-authenticated Cache-Control %j private", async (upstream, expected) => {
    const { call } = setup(() => new Response("{}", { headers: { "cache-control": upstream } }));
    const res = await call(["items"]);
    expect(res.headers.get("cache-control")).toBe(expected);
    expect(res.headers.get("vary")).toBe("Cookie");
  });

  it("keeps anonymous Cache-Control but still varies on Cookie", async () => {
    const { call } = setup(() => new Response("{}", { headers: { "cache-control": "public, max-age=60" } }), {
      requireSession: false,
    });
    const res = await call(["items"], { token: null });
    expect(res.headers.get("cache-control")).toBe("public, max-age=60");
    expect(res.headers.get("vary")).toBe("Cookie");
  });

  it.each<[string | null, string]>([
    [null, "Cookie"],
    ["Accept-Language", "Accept-Language, Cookie"],
    ["accept, cookie", "accept, cookie"],
    ["*", "*"],
  ])("merges upstream Vary %j with Cookie", async (upstream, expected) => {
    const headers: Record<string, string> = upstream === null ? {} : { vary: upstream };
    for (const opts of [{}, { token: null }] satisfies RequestOptions[]) {
      const { call } = setup(() => new Response("{}", { headers }), { requireSession: false });
      const res = await call(["items"], opts);
      expect(res.headers.get("vary")).toBe(expected);
    }
  });

  it.each<[string, RequestOptions]>([
    ["with a session", {}],
    ["anonymously", { token: null }],
  ])("treats a blank upstream Cache-Control as absent %s", async (_label, opts) => {
    const { call } = setup(() => new Response("{}", { headers: { "cache-control": "  " } }), { requireSession: false });
    const res = await call(["items"], opts);
    expect(res.headers.get("cache-control")).toBe("no-store");
  });

  it("defaults Cache-Control to no-store and echoes our correlation id", async () => {
    const { call, calls } = setup(() => new Response("{}"));
    const res = await call(["items"]);
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(res.headers.get("x-correlation-id")).toBe(calls[0]?.headers.get("x-correlation-id"));
  });

  it("replaces a malformed upstream correlation id", async () => {
    const { call, calls } = setup(() => new Response("{}", { headers: { "x-correlation-id": "a b c" } }));
    const res = await call(["items"]);
    expect(res.headers.get("x-correlation-id")).toBe(calls[0]?.headers.get("x-correlation-id"));
  });

  it("can disable the response CSP", async () => {
    const { call } = setup(() => new Response("{}"), { responseCsp: null });
    const res = await call(["items"]);
    expect(res.headers.has("content-security-policy")).toBe(false);
  });

  it.each([
    ["https://evil.example.com/x", null],
    ["//evil.example.com/x", null],
    ["/\\evil.example.com", null],
    ["/a\tb", null],
    ["/a b", null],
    ["relative/no-slash", null],
    ["javascript:alert(1)", null],
    ["/items/1?x=1#h", "/items/1?x=1#h"],
    ["/a/../b", "/b"],
  ])("sanitizes upstream Location %j", async (location, expected) => {
    const { call } = setup(() => new Response(null, { status: 302, headers: { location } }));
    const res = await call(["items"]);
    expect(res.status).toBe(302);
    expect(res.headers.get("location")).toBe(expected);
  });

  it("rewrites upstream-prefixed Location onto mountPath", async () => {
    const { call } = setup(() => new Response(null, { status: 201, headers: { location: "/api/v1/items/7?x=1" } }), {
      mountPath: "/api/proxy",
    });
    const res = await call(["items"], { method: "POST", body: "{}", headers: sameOriginHeaders() });
    expect(res.headers.get("location")).toBe("/api/proxy/items/7?x=1");
  });

  it.each(["/api/v1/items/7", "/api/v1", "/api/v1/../v1/items"])(
    "drops an upstream-prefixed Location %j when mountPath is not set",
    async (location) => {
      const { call } = setup(() => new Response(null, { status: 201, headers: { location } }));
      const res = await call(["items"], { method: "POST", body: "{}", headers: sameOriginHeaders() });
      expect(res.status).toBe(201);
      expect(res.headers.has("location")).toBe(false);
    },
  );

  it("streams binary bodies intact", async () => {
    const payload = randomBytes(300_000);
    const allBytes = Uint8Array.from({ length: 256 }, (_, i) => i);
    payload.set(allBytes, 0);
    const { call } = setup(
      () =>
        new Response(
          new ReadableStream<Uint8Array>({
            start(controller) {
              for (let i = 0; i < payload.length; i += 65_536) controller.enqueue(payload.slice(i, i + 65_536));
              controller.close();
            },
          }),
          { headers: { "content-type": "application/octet-stream" } },
        ),
    );
    const res = await call(["files", "blob"]);
    expect(res.body).toBeInstanceOf(ReadableStream);
    const received = new Uint8Array(await res.arrayBuffer());
    expect(received.byteLength).toBe(payload.byteLength);
    expect(Buffer.compare(Buffer.from(received), Buffer.from(payload))).toBe(0);
  });

  it("forwards binary request bodies intact", async () => {
    const { call, calls } = setup(undefined, { allowedContentTypes: ["application/octet-stream"] });
    const payload = randomBytes(4096);
    await call(["files"], {
      method: "PUT",
      body: payload,
      headers: sameOriginHeaders({ "content-type": "application/octet-stream" }),
    });
    expect(Buffer.compare(Buffer.from(calls[0]?.body ?? []), Buffer.from(payload))).toBe(0);
  });

  it("clears the session cookie on upstream 401 when configured", async () => {
    const { call } = setup(() => new Response("{}", { status: 401 }), { clearSessionOnUpstream401: true });
    const res = await call(["items"]);
    expect(res.status).toBe(401);
    const [cookie] = res.headers.getSetCookie();
    expect(cookie).toMatch(/^__Host-session=; Path=\/; Max-Age=0; Expires=/);
  });

  it("leaves the session cookie alone on upstream 401 by default", async () => {
    const { call } = setup(() => new Response("{}", { status: 401 }));
    const res = await call(["items"]);
    expect(res.headers.getSetCookie()).toEqual([]);
  });

  it("maps an out-of-range upstream status to 502", async () => {
    const cancel = vi.fn(async () => undefined);
    const odd = { status: 199, headers: new Headers(), body: { cancel } } as unknown as Response;
    const { call } = setup(() => odd);
    const res = await call(["items"]);
    expect(res.status).toBe(502);
    expect((await envelope(res)).error.error_code).toBe("UPSTREAM_INVALID_RESPONSE");
    expect(cancel).toHaveBeenCalled();
  });
});

describe("upstream failures", () => {
  it("answers 504 on timeout without leaking internals", async () => {
    const { call } = setup(
      (recorded) =>
        new Promise<Response>((_resolve, reject) => {
          recorded.init.signal?.addEventListener("abort", () =>
            reject(new DOMException(`aborted request to ${UPSTREAM_ORIGIN}`, "AbortError")),
          );
        }),
      { timeoutMs: 20 },
    );
    // The fake's rejection message names the upstream host; the envelope must not.
    const res = await call(["items"]);
    expect(res.status).toBe(504);
    const text = await res.text();
    expect(text).not.toContain("api.example.internal");
    const body = JSON.parse(text) as { error: { error_code: string; details: unknown; correlation_id: string } };
    expect(body.error.error_code).toBe("UPSTREAM_TIMEOUT");
    expect(body.error.details).toBeNull();
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(res.headers.get("content-type")).toBe("application/json; charset=utf-8");
    expect(res.headers.get("x-correlation-id")).toBe(body.error.correlation_id);
  });

  it("answers 502 on connection errors without leaking internals", async () => {
    const { call } = setup(() => {
      throw new TypeError("fetch failed: connect ECONNREFUSED 192.0.2.5:8000 api.example.internal");
    });
    const res = await call(["items"]);
    expect(res.status).toBe(502);
    const text = await res.text();
    expect(text).not.toMatch(/ECONNREFUSED|192\.0\.2\.5|api\.example\.internal/);
    expect(JSON.parse(text)).toEqual({
      error: {
        error_code: "UPSTREAM_UNAVAILABLE",
        message: "Upstream request failed",
        details: null,
        correlation_id: expect.any(String),
      },
    });
  });

  const abortable = (recorded: { init: RequestInit }) =>
    new Promise<Response>((_resolve, reject) => {
      const signal = recorded.init.signal as AbortSignal;
      const fail = () => reject(new DOMException("aborted", "AbortError"));
      if (signal.aborted) fail();
      else signal.addEventListener("abort", fail);
    });

  it.each([
    ["before the upstream call starts", false],
    ["while the upstream call is pending", true],
  ])("aborts the upstream call when the client disconnects %s", async (_label, waitForFetch) => {
    const client = new AbortController();
    const { proxy, fn } = setup(abortable, { timeoutMs: 60_000 });
    const request = new Request(`${APP_ORIGIN}/api/proxy/items`, {
      headers: { cookie: `${SESSION_COOKIE}=${randomSecret(8)}` },
      signal: client.signal,
    });
    const pending = proxy(request, { path: ["items"] });
    if (waitForFetch) await vi.waitFor(() => expect(fn).toHaveBeenCalled());
    client.abort();
    const res = await pending;
    expect(res.status).toBe(499);
    expect((await envelope(res)).error.error_code).toBe("CLIENT_CLOSED");
  });
});

describe("createBffRouteHandlers", () => {
  it("exposes every method and accepts promised params", async () => {
    const fake = fakeFetch(() => new Response('{"ok":true}', { headers: { "content-type": "application/json" } }));
    const handlers = createBffRouteHandlers({ upstreamOrigin: UPSTREAM_ORIGIN, sessionCookie: SESSION_COOKIE, fetch: fake.fetch });
    expect(Object.keys(handlers).sort()).toEqual(["DELETE", "GET", "HEAD", "PATCH", "POST", "PUT"]);
    const res = await handlers.GET(bffRequest("items/1"), { params: Promise.resolve({ path: ["items", "1"] }) });
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ ok: true });
    expect(fake.calls[0]?.url.pathname).toBe("/api/v1/items/1");
  });
});
