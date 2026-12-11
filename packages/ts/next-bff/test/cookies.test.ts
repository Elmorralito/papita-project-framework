import { afterEach, describe, expect, it, vi } from "vitest";

import {
  DEFAULT_INSECURE_SESSION_COOKIE,
  DEFAULT_SESSION_COOKIE,
  SESSION_MAX_AGE_BOUNDS,
  clampMaxAge,
  clearSessionCookie,
  defaultSessionCookieName,
  hasSecurePrefix,
  insecureCookiesAllowed,
  isValidCookieName,
  isValidCookieValue,
  parseCookieHeader,
  readCookie,
  readSessionToken,
  resolveSecure,
  serializeCookie,
  setSessionCookie,
} from "../src/index.js";
import { APP_ORIGIN, randomSecret } from "./helpers.js";

afterEach(() => {
  vi.unstubAllEnvs();
});

function enableInsecure(nodeEnv = "development") {
  vi.stubEnv("NODE_ENV", nodeEnv);
  vi.stubEnv("PAPITA_INSECURE_COOKIES", "1");
}

/** Runs `fn` with `globalThis.process` removed, as on Edge runtimes. */
function withoutProcess<T>(fn: () => T): T {
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, "process");
  Object.defineProperty(globalThis, "process", { value: undefined, configurable: true, writable: true });
  try {
    return fn();
  } finally {
    if (descriptor !== undefined) Object.defineProperty(globalThis, "process", descriptor);
  }
}

describe("insecure-dev switch", () => {
  it.each<[string | undefined, string | undefined, boolean]>([
    ["development", "1", true],
    ["test", "1", true],
    [undefined, "1", true],
    ["production", "1", false],
    ["development", undefined, false],
    ["development", "true", false],
    ["development", "0", false],
    ["development", " 1", false],
  ])("NODE_ENV=%s PAPITA_INSECURE_COOKIES=%s -> %s", (nodeEnv, flag, expected) => {
    vi.stubEnv("NODE_ENV", nodeEnv);
    vi.stubEnv("PAPITA_INSECURE_COOKIES", flag);
    expect(insecureCookiesAllowed()).toBe(expected);
    expect(resolveSecure()).toBe(!expected);
    expect(defaultSessionCookieName()).toBe(expected ? DEFAULT_INSECURE_SESSION_COOKIE : DEFAULT_SESSION_COOKIE);
  });

  it("stays secure when process is unavailable (Edge)", () => {
    const result = withoutProcess(() => ({
      insecure: insecureCookiesAllowed(),
      secure: resolveSecure(false),
      name: defaultSessionCookieName(),
    }));
    expect(result).toEqual({ insecure: false, secure: true, name: "__Host-session" });
  });

  it("lets secure: true win over the switch", () => {
    enableInsecure();
    expect(resolveSecure(true)).toBe(true);
    expect(resolveSecure(false)).toBe(false);
  });
});

describe("setSessionCookie", () => {
  it("emits a hardened __Host- cookie by default", () => {
    const headers = new Headers();
    const token = randomSecret(16);
    setSessionCookie(headers, token);
    expect(headers.getSetCookie()).toEqual([
      `__Host-session=${token}; Path=/; Max-Age=604800; HttpOnly; Secure; SameSite=Strict`,
    ]);
  });

  it("ignores secure: false outside the insecure-dev switch", () => {
    vi.stubEnv("NODE_ENV", "production");
    vi.stubEnv("PAPITA_INSECURE_COOKIES", "1");
    const headers = new Headers();
    setSessionCookie(headers, "abc", { secure: false });
    expect(headers.getSetCookie()[0]).toContain("; Secure");
    expect(headers.getSetCookie()[0]).toMatch(/^__Host-session=/);
  });

  it("drops Secure and the __Host- prefix only under the insecure-dev switch", () => {
    enableInsecure();
    const headers = new Headers();
    setSessionCookie(headers, "abc");
    expect(headers.getSetCookie()).toEqual(["session=abc; Path=/; Max-Age=604800; HttpOnly; SameSite=Strict"]);
  });

  it("keeps the readers' default name when secure: true is forced under the switch", () => {
    enableInsecure();
    const headers = new Headers();
    const token = randomSecret(16);
    setSessionCookie(headers, token, { secure: true });
    const [cookie] = headers.getSetCookie();
    expect(cookie).toBe(`session=${token}; Path=/; Max-Age=604800; HttpOnly; Secure; SameSite=Strict`);
    const request = new Request(`${APP_ORIGIN}/`, { headers: { cookie: cookie!.split(";", 1)[0]! } });
    expect(readSessionToken(request)).toBe(token);
    clearSessionCookie(headers, { secure: true });
    expect(headers.getSetCookie()[1]).toMatch(/^session=; Path=\/; Max-Age=0; Expires=.*; Secure; SameSite=Strict$/);
  });

  it("forces Secure for an explicit prefixed name even under the switch", () => {
    enableInsecure();
    const headers = new Headers();
    setSessionCookie(headers, "abc", { name: "__Host-app" });
    setSessionCookie(headers, "abc", { name: "__Secure-app" });
    for (const cookie of headers.getSetCookie()) expect(cookie).toContain("; Secure");
  });

  it.each<[number | undefined, number]>([
    [1, SESSION_MAX_AGE_BOUNDS.min],
    [3600, 3600],
    [10 ** 9, SESSION_MAX_AGE_BOUNDS.max],
    [Number.NaN, SESSION_MAX_AGE_BOUNDS.min],
    [-5, SESSION_MAX_AGE_BOUNDS.min],
    [90.9, 90],
    [undefined, SESSION_MAX_AGE_BOUNDS.max],
  ])("clamps maxAgeSeconds %s to %i", (maxAgeSeconds, expected) => {
    const headers = new Headers();
    setSessionCookie(headers, "abc", maxAgeSeconds === undefined ? {} : { maxAgeSeconds });
    expect(headers.getSetCookie()[0]).toContain(`; Max-Age=${expected};`);
  });

  it("rejects empty and malformed tokens", () => {
    expect(() => setSessionCookie(new Headers(), "")).toThrow(TypeError);
    expect(() => setSessionCookie(new Headers(), "a;b")).toThrow(TypeError);
    expect(() => setSessionCookie(new Headers(), "a b")).toThrow(TypeError);
  });

  it("clearSessionCookie expires the cookie with the same attributes", () => {
    const headers = new Headers();
    clearSessionCookie(headers);
    expect(headers.getSetCookie()).toEqual([
      "__Host-session=; Path=/; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT; HttpOnly; Secure; SameSite=Strict",
    ]);
  });
});

describe("clampMaxAge", () => {
  it("accepts numeric strings and custom bounds", () => {
    expect(clampMaxAge("120")).toBe(120);
    expect(clampMaxAge("nope")).toBe(SESSION_MAX_AGE_BOUNDS.min);
    expect(clampMaxAge(Infinity)).toBe(SESSION_MAX_AGE_BOUNDS.min);
    expect(clampMaxAge(5, { min: 10, max: 20 })).toBe(10);
    expect(clampMaxAge(50, { min: 10, max: 20 })).toBe(20);
  });
});

describe("serializeCookie", () => {
  it.each(["", "a b", "a;b", "a=b", "a,b", "a\"b", "caf\u00e9", "a\tb", "a\u0000"])("rejects name %j", (name) => {
    expect(isValidCookieName(name)).toBe(false);
    expect(() => serializeCookie(name, "v")).toThrow(TypeError);
  });

  it.each(["a;b", "a b", 'a"b', "a,b", "a\\b", "caf\u00e9", "a\nb", "a\u007f"])("rejects value %j", (value) => {
    expect(isValidCookieValue(value)).toBe(false);
    expect(() => serializeCookie("n", value)).toThrow(TypeError);
  });

  it("accepts RFC 6265 tokens and base64url values", () => {
    expect(isValidCookieName("__Host-a.b_c~1")).toBe(true);
    expect(isValidCookieValue("")).toBe(true);
    expect(serializeCookie("n", "A-z_0.9~+/=")).toBe("n=A-z_0.9~+/=; Path=/");
  });

  it.each(["x", "/a;b", "/a b", "/a\u0000"])("rejects path %j", (path) => {
    expect(() => serializeCookie("n", "v", { path })).toThrow(TypeError);
  });

  it("enforces prefix and SameSite=None rules", () => {
    expect(() => serializeCookie("__Host-n", "v")).toThrow(/Secure and Path/);
    expect(() => serializeCookie("__Host-n", "v", { secure: true, path: "/sub" })).toThrow(/Secure and Path/);
    expect(() => serializeCookie("__Secure-n", "v")).toThrow(/__Secure-/);
    expect(() => serializeCookie("n", "v", { sameSite: "None" })).toThrow(/SameSite=None/);
    expect(serializeCookie("__Host-n", "v", { secure: true })).toBe("__Host-n=v; Path=/; Secure");
    expect(serializeCookie("n", "v", { secure: true, sameSite: "None" })).toBe("n=v; Path=/; Secure; SameSite=None");
  });

  it("validates Max-Age and Expires, capping Max-Age at 400 days", () => {
    expect(() => serializeCookie("n", "v", { maxAge: -1 })).toThrow(RangeError);
    expect(() => serializeCookie("n", "v", { maxAge: 1.5 })).toThrow(RangeError);
    expect(() => serializeCookie("n", "v", { expires: new Date(Number.NaN) })).toThrow(RangeError);
    expect(serializeCookie("n", "v", { maxAge: 10 ** 10 })).toBe(`n=v; Path=/; Max-Age=${60 * 60 * 24 * 400}`);
  });

  it("rejects cookies over 4096 bytes", () => {
    expect(() => serializeCookie("n", "a".repeat(4095))).toThrow(RangeError);
    expect(serializeCookie("n", "a".repeat(4094))).toHaveLength(4096 + "; Path=/".length);
  });
});

describe("parseCookieHeader / readCookie", () => {
  it("parses pairs, keeps the first occurrence and strips quotes", () => {
    const parsed = parseCookieHeader(' a=1; b="two"; a=3; =nameless; novalue; c=; bad name=x; d=x;y ');
    expect([...parsed]).toEqual([
      ["a", "1"],
      ["b", "two"],
      ["c", ""],
      ["d", "x"],
    ]);
  });

  it("skips malformed values", () => {
    expect(parseCookieHeader("a=x y; b=ok").get("a")).toBeUndefined();
    expect(parseCookieHeader("a=caf\u00e9; b=ok").get("b")).toBe("ok");
  });

  it("handles missing headers", () => {
    expect(parseCookieHeader(null).size).toBe(0);
    expect(parseCookieHeader(undefined).size).toBe(0);
    expect(parseCookieHeader("").size).toBe(0);
  });

  it("returns null for absent or empty cookies", () => {
    const request = new Request(APP_ORIGIN, { headers: { cookie: "__Host-session=; other=1" } });
    expect(readCookie(request, "__Host-session")).toBeNull();
    expect(readCookie(request, "missing")).toBeNull();
    expect(readCookie(request, "other")).toBe("1");
  });

  it("readSessionToken uses the mode-dependent default name", () => {
    const request = new Request(APP_ORIGIN, { headers: { cookie: "__Host-session=secure-tok; session=dev-tok" } });
    expect(readSessionToken(request)).toBe("secure-tok");
    expect(readSessionToken(request, "session")).toBe("dev-tok");
    enableInsecure();
    expect(readSessionToken(request)).toBe("dev-tok");
  });

  it("hasSecurePrefix recognises both prefixes", () => {
    expect(hasSecurePrefix("__Host-x")).toBe(true);
    expect(hasSecurePrefix("__Secure-x")).toBe(true);
    expect(hasSecurePrefix("__host-x")).toBe(false);
    expect(hasSecurePrefix("session")).toBe(false);
  });
});
