import { createHash } from "node:crypto";

import { describe, expect, it } from "vitest";

import {
  CORRELATION_HEADER,
  base64UrlDecode,
  base64UrlEncode,
  errorResponse,
  isSafeMethod,
  isValidCorrelationId,
  pkce,
  pkceChallenge,
  randomToken,
  resolveCorrelationId,
  timingSafeEqual,
} from "../src/index.js";
import { APP_ORIGIN, randomBytes } from "./helpers.js";

const BASE64URL = /^[A-Za-z0-9_-]+$/;

describe("randomToken", () => {
  it.each<[number, number]>([
    [16, 22],
    [32, 43],
    [64, 86],
    [1024, 1366],
  ])("%i bytes -> %i base64url chars", (bytes, length) => {
    const token = randomToken(bytes);
    expect(token).toHaveLength(length);
    expect(token).toMatch(BASE64URL);
    expect(base64UrlDecode(token)?.length).toBe(bytes);
  });

  it("defaults to 32 bytes and is unique", () => {
    const tokens = new Set(Array.from({ length: 200 }, () => randomToken()));
    expect(tokens.size).toBe(200);
    for (const token of tokens) expect(token).toHaveLength(43);
  });

  it.each([0, 8, 15, 1025, 16.5, Number.NaN])("rejects %s bytes", (bytes) => {
    expect(() => randomToken(bytes)).toThrow(RangeError);
  });
});

describe("timingSafeEqual", () => {
  it.each<[string | Uint8Array, string | Uint8Array, boolean]>([
    ["abc", "abc", true],
    ["", "", true],
    ["abc", "abd", false],
    ["abc", "ab", false],
    ["ab", "abc", false],
    ["abc", "", false],
    ["caf\u00e9", "caf\u00e9", true],
    ["caf\u00e9", "cafe", false],
    [new Uint8Array([1, 2, 3]), new Uint8Array([1, 2, 3]), true],
    [new Uint8Array([1, 2, 3]), new Uint8Array([1, 2, 4]), false],
    [new Uint8Array([0]), new Uint8Array([]), false],
    ["abc", new Uint8Array([97, 98, 99]), true],
  ])("%j vs %j -> %s", (a, b, expected) => {
    expect(timingSafeEqual(a, b)).toBe(expected);
  });

  it("detects a difference in the last byte of a long input", () => {
    const a = randomBytes(4096);
    const b = a.slice();
    expect(timingSafeEqual(a, b)).toBe(true);
    b[4095] = (b[4095] ?? 0) ^ 1;
    expect(timingSafeEqual(a, b)).toBe(false);
  });
});

describe("pkce", () => {
  const s256 = (verifier: string) => createHash("sha256").update(verifier).digest("base64url");

  it("produces an RFC 7636 S256 pair", async () => {
    const pair = await pkce();
    expect(pair.method).toBe("S256");
    expect(pair.verifier).toMatch(/^[A-Za-z0-9._~-]{43,128}$/);
    expect(pair.challenge).toBe(s256(pair.verifier));
    expect(pair.challenge).toHaveLength(43);
  });

  it("produces a fresh verifier each time", async () => {
    const [a, b] = await Promise.all([pkce(), pkce()]);
    expect(a.verifier).not.toBe(b.verifier);
  });

  it("pkceChallenge matches an independent SHA-256 for every length bound", async () => {
    for (const verifier of [randomToken(32), `${randomToken(96)}`.slice(0, 128), "a.b~c_d-".repeat(6)]) {
      expect(await pkceChallenge(verifier)).toBe(s256(verifier));
    }
  });

  it.each(["", "a".repeat(42), "a".repeat(129), `${"a".repeat(42)}+`, `${"a".repeat(42)}/`, `${"a".repeat(42)} `])(
    "pkceChallenge rejects %j",
    async (verifier) => {
      await expect(pkceChallenge(verifier)).rejects.toThrow(TypeError);
    },
  );
});

describe("base64url", () => {
  it("round-trips arbitrary bytes, including large inputs", () => {
    for (const length of [0, 1, 2, 3, 4, 31, 32, 33, 100, 70_000]) {
      const bytes = randomBytes(length);
      const encoded = base64UrlEncode(bytes);
      expect(encoded).toMatch(/^[A-Za-z0-9_-]*$/);
      expect(encoded).not.toContain("=");
      expect(base64UrlDecode(encoded)).toEqual(bytes);
    }
  });

  it("matches Node's base64url", () => {
    const bytes = randomBytes(257);
    expect(base64UrlEncode(bytes)).toBe(Buffer.from(bytes).toString("base64url"));
  });

  it.each(["a+b", "a/bc", "abc=", "a", "abcde", "a b", "ab\n", "AB", "AAB"])("rejects %j", (value) => {
    expect(base64UrlDecode(value)).toBeNull();
  });
});

describe("error envelope", () => {
  it("builds a non-cacheable JSON envelope", async () => {
    const res = errorResponse(418, "TEAPOT", "Short and stout", "corr-1", { "Retry-After": "5" });
    expect(res.status).toBe(418);
    expect(res.headers.get("content-type")).toBe("application/json; charset=utf-8");
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(res.headers.get("x-content-type-options")).toBe("nosniff");
    expect(res.headers.get(CORRELATION_HEADER)).toBe("corr-1");
    expect(res.headers.get("retry-after")).toBe("5");
    expect(await res.json()).toEqual({
      error: { error_code: "TEAPOT", message: "Short and stout", details: null, correlation_id: "corr-1" },
    });
  });

  it("validates and resolves correlation ids", () => {
    expect(isValidCorrelationId("abc-123._")).toBe(true);
    expect(isValidCorrelationId("abc-123._:")).toBe(false);
    expect(isValidCorrelationId("abc-123")).toBe(false);
    expect(isValidCorrelationId("a".repeat(128))).toBe(true);
    expect(isValidCorrelationId("a".repeat(129))).toBe(false);
    expect(isValidCorrelationId("")).toBe(false);
    expect(isValidCorrelationId("a b")).toBe(false);
    expect(isValidCorrelationId(null)).toBe(false);
    const own = new Request(APP_ORIGIN, { headers: { [CORRELATION_HEADER]: "abc-1234" } });
    expect(resolveCorrelationId(own)).toBe("abc-1234");
    const bad = new Request(APP_ORIGIN, { headers: { [CORRELATION_HEADER]: "<script>" } });
    expect(resolveCorrelationId(bad)).toMatch(/^[0-9a-f-]{36}$/);
  });

  it("classifies safe methods case-insensitively", () => {
    expect(["GET", "head", "Options"].every(isSafeMethod)).toBe(true);
    expect(["POST", "put", "PATCH", "DELETE"].some(isSafeMethod)).toBe(false);
  });
});
