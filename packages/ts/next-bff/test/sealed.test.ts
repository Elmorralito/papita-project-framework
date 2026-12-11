import { afterEach, describe, expect, it, vi } from "vitest";

import { base64UrlDecode, base64UrlEncode, sealedCookie, type SealedCookieOptions } from "../src/index.js";
import { APP_ORIGIN, randomBytes, randomSecret } from "./helpers.js";

interface State {
  state: string;
  verifier: string;
}

const isState = (value: unknown): value is State =>
  typeof value === "object" &&
  value !== null &&
  typeof (value as State).state === "string" &&
  typeof (value as State).verifier === "string";

const anything = (value: unknown): value is unknown => value !== undefined;

function makeState(): State {
  return { state: randomSecret(16), verifier: randomSecret(32) };
}

function clock(startMs = 1_700_000_000_000) {
  let current = startMs;
  return {
    now: () => current,
    advance: (seconds: number) => {
      current += seconds * 1000;
    },
  };
}

function options(overrides: Partial<SealedCookieOptions<State>> = {}): SealedCookieOptions<State> {
  return { secret: randomSecret(32), maxAgeSeconds: 600, guard: isState, ...overrides };
}

/** Flips one base64url character in part `index` of a dotted token. */
function tamper(token: string, index: number): string {
  const parts = token.split(".");
  const part = parts[index] as string;
  const position = Math.floor(part.length / 2);
  const replacement = part[position] === "A" ? "B" : "A";
  parts[index] = `${part.slice(0, position)}${replacement}${part.slice(position + 1)}`;
  return parts.join(".");
}

/** Re-implements the documented signed format so malformed payloads can be authenticated. */
async function forgeSigned(secret: string, name: string, payload: string): Promise<string> {
  const encoder = new TextEncoder();
  const base = await crypto.subtle.importKey("raw", encoder.encode(secret), "HKDF", false, ["deriveKey"]);
  const key = await crypto.subtle.deriveKey(
    {
      name: "HKDF",
      hash: "SHA-256",
      salt: encoder.encode("papita-next-bff/sealed-cookie/v1"),
      info: encoder.encode(`mac:${name}`),
    },
    base,
    { name: "HMAC", hash: "SHA-256", length: 256 },
    false,
    ["sign"],
  );
  const body = base64UrlEncode(encoder.encode(payload));
  const mac = new Uint8Array(await crypto.subtle.sign("HMAC", key, encoder.encode(`s1.${body}`)));
  return `s1.${body}.${base64UrlEncode(mac)}`;
}

afterEach(() => {
  vi.unstubAllEnvs();
});

describe("sealedCookie configuration", () => {
  it("requires a secret of at least 32 bytes", () => {
    expect(() => sealedCookie("oidc", options({ secret: "x".repeat(31) }))).toThrow(RangeError);
    expect(() => sealedCookie("oidc", options({ secret: randomBytes(31) }))).toThrow(RangeError);
    expect(() => sealedCookie("oidc", options({ secret: randomBytes(32) }))).not.toThrow();
    // 16 two-byte characters = 32 UTF-8 bytes.
    expect(() => sealedCookie("oidc", options({ secret: "\u00e9".repeat(16) }))).not.toThrow();
  });

  it("validates previous secrets too", () => {
    expect(() => sealedCookie("oidc", options({ previousSecrets: ["short"] }))).toThrow(RangeError);
  });

  it.each([0, -1, 1.5, Number.NaN, 60 * 60 * 24 * 400 + 1])("rejects maxAgeSeconds %s", (maxAgeSeconds) => {
    expect(() => sealedCookie("oidc", options({ maxAgeSeconds }))).toThrow(RangeError);
  });

  it("rejects invalid names and a missing guard", () => {
    expect(() => sealedCookie("bad name", options())).toThrow(TypeError);
    expect(() => sealedCookie("a;b", options())).toThrow(TypeError);
    expect(() => sealedCookie("oidc", options({ guard: undefined as unknown as typeof isState }))).toThrow(TypeError);
  });
});

describe.each([
  ["HMAC-SHA256 signed", false, "s1"],
  ["AES-256-GCM encrypted", true, "e1"],
])("sealedCookie (%s)", (_label, encrypt, tag) => {
  it("round-trips a value", async () => {
    const cookie = sealedCookie("oidc", options({ encrypt }));
    const value = makeState();
    const sealed = await cookie.seal(value);
    expect(sealed.split(".")).toHaveLength(3);
    expect(sealed.startsWith(`${tag}.`)).toBe(true);
    expect(await cookie.unseal(sealed)).toEqual(value);
  });

  it.each([0, 1, 2])("rejects tampering in part %i", async (index) => {
    const cookie = sealedCookie("oidc", options({ encrypt }));
    const sealed = await cookie.seal(makeState());
    expect(await cookie.unseal(tamper(sealed, index))).toBeNull();
  });

  it.each<[string, (sealed: string) => string]>([
    ["extra part", (s) => `${s}.x`],
    ["missing part", (s) => s.split(".").slice(0, 2).join(".")],
    ["padding", (s) => `${s}=`],
    ["standard base64 character", (s) => `${s.slice(0, s.lastIndexOf(".") + 1)}+${s.slice(s.lastIndexOf(".") + 2)}`],
    ["truncated last part", (s) => s.slice(0, -2)],
    ["whitespace", (s) => ` ${s}`],
  ])("rejects malformed input: %s", async (_name, mutate) => {
    const cookie = sealedCookie("oidc", options({ encrypt }));
    const sealed = await cookie.seal(makeState());
    expect(await cookie.unseal(mutate(sealed))).toBeNull();
  });

  it.each([null, undefined, "", "x", "a.b.c", "x".repeat(5000)])("returns null for %j", async (raw) => {
    const cookie = sealedCookie("oidc", options({ encrypt }));
    expect(await cookie.unseal(raw)).toBeNull();
  });

  it("expires after maxAgeSeconds", async () => {
    const time = clock();
    const cookie = sealedCookie("oidc", options({ encrypt, maxAgeSeconds: 60, now: time.now }));
    const value = makeState();
    const sealed = await cookie.seal(value);
    time.advance(59);
    expect(await cookie.unseal(sealed)).toEqual(value);
    time.advance(1);
    expect(await cookie.unseal(sealed)).toBeNull();
  });

  it("rejects values whose expiry is further out than maxAgeSeconds", async () => {
    const secret = randomSecret(32);
    const future = clock(Date.now() + 3_600_000);
    const sealer = sealedCookie("oidc", options({ secret, encrypt, now: future.now }));
    const reader = sealedCookie("oidc", options({ secret, encrypt }));
    expect(await reader.unseal(await sealer.seal(makeState()))).toBeNull();
  });

  it("binds values to the cookie name", async () => {
    const secret = randomSecret(32);
    const a = sealedCookie("oidc_a", options({ secret, encrypt }));
    const b = sealedCookie("oidc_b", options({ secret, encrypt }));
    expect(await b.unseal(await a.seal(makeState()))).toBeNull();
  });

  it("rejects values sealed with another secret and accepts rotated ones", async () => {
    const oldSecret = randomSecret(32);
    const old = sealedCookie("oidc", options({ secret: oldSecret, encrypt }));
    const other = sealedCookie("oidc", options({ encrypt }));
    const rotated = sealedCookie("oidc", options({ secret: randomSecret(32), previousSecrets: [oldSecret], encrypt }));
    const value = makeState();
    const sealedWithOld = await old.seal(value);
    expect(await other.unseal(sealedWithOld)).toBeNull();
    expect(await rotated.unseal(sealedWithOld)).toEqual(value);
    const sealedWithNew = await rotated.seal(value);
    expect(await old.unseal(sealedWithNew)).toBeNull();
  });

  it("enforces the guard on seal and unseal", async () => {
    const secret = randomSecret(32);
    const loose = sealedCookie<unknown>("oidc", { secret, maxAgeSeconds: 600, guard: anything, encrypt });
    const strict = sealedCookie("oidc", options({ secret, encrypt }));
    await expect(strict.seal({ state: 1 } as unknown as State)).rejects.toThrow(TypeError);
    expect(await strict.unseal(await loose.seal({ state: "only-state" }))).toBeNull();
    expect(await strict.unseal(await loose.seal(["array"]))).toBeNull();
  });

  it("refuses values that exceed the cookie size limit", async () => {
    const cookie = sealedCookie<unknown>("oidc", { secret: randomSecret(32), maxAgeSeconds: 600, guard: anything, encrypt });
    await expect(cookie.seal({ blob: "a".repeat(4000) })).rejects.toThrow(RangeError);
  });

  it("does not accept the other mode's format", async () => {
    const secret = randomSecret(32);
    const mine = sealedCookie("oidc", options({ secret, encrypt }));
    const theirs = sealedCookie("oidc", options({ secret, encrypt: !encrypt }));
    expect(await mine.unseal(await theirs.seal(makeState()))).toBeNull();
  });

  it("sets, reads and clears the cookie", async () => {
    const cookie = sealedCookie("__Host-oidc", options({ encrypt }));
    const value = makeState();
    const headers = new Headers();
    await cookie.setCookie(headers, value);
    cookie.clearCookie(headers);
    const [set, cleared] = headers.getSetCookie() as [string, string];
    expect(set).toMatch(new RegExp(`^__Host-oidc=${tag}\\.[^;]+; Path=/; Max-Age=600; HttpOnly; Secure; SameSite=Lax$`));
    expect(cleared).toBe("__Host-oidc=; Path=/; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT; HttpOnly; Secure; SameSite=Lax");

    const raw = set.slice("__Host-oidc=".length, set.indexOf(";"));
    const request = new Request(APP_ORIGIN, { headers: { cookie: `__Host-oidc=${raw}` } });
    expect(await cookie.read(request)).toEqual(value);
    expect(await cookie.read(new Request(APP_ORIGIN))).toBeNull();
  });

  it("honours attribute overrides and the insecure-dev switch", async () => {
    vi.stubEnv("NODE_ENV", "development");
    vi.stubEnv("PAPITA_INSECURE_COOKIES", "1");
    const cookie = sealedCookie("oidc", options({ encrypt }));
    const headers = new Headers();
    await cookie.setCookie(headers, makeState(), { path: "/auth", sameSite: "Strict" });
    expect(headers.getSetCookie()[0]).toMatch(/; Path=\/auth; Max-Age=600; HttpOnly; SameSite=Strict$/);
    const prefixed = sealedCookie("__Secure-oidc", options({ encrypt }));
    prefixed.clearCookie(headers);
    expect(headers.getSetCookie()[1]).toContain("; Secure");
  });
});

describe("sealedCookie (signed) internals", () => {
  it("keeps the payload readable but authenticated", async () => {
    const cookie = sealedCookie("oidc", options());
    const value = makeState();
    const [, payload] = (await cookie.seal(value)).split(".") as [string, string, string];
    const decoded = JSON.parse(new TextDecoder().decode(base64UrlDecode(payload) ?? new Uint8Array())) as {
      v: State;
      exp: number;
    };
    expect(decoded.v).toEqual(value);
    expect(Number.isInteger(decoded.exp)).toBe(true);
  });

  it.each([
    ["non-JSON", "not json"],
    ["JSON null", "null"],
    ["JSON array", "[1]"],
    ["missing exp", '{"v":{"state":"a","verifier":"b"}}'],
    ["string exp", '{"v":{"state":"a","verifier":"b"},"exp":"9999999999"}'],
    ["fractional exp", '{"v":{"state":"a","verifier":"b"},"exp":1.5}'],
  ])("rejects an authenticated but malformed payload: %s", async (_label, payload) => {
    const secret = randomSecret(32);
    const cookie = sealedCookie("oidc", options({ secret }));
    expect(await cookie.unseal(await forgeSigned(secret, "oidc", payload))).toBeNull();
  });

  it("accepts a correctly forged payload (format check for the helper)", async () => {
    const secret = randomSecret(32);
    const cookie = sealedCookie("oidc", options({ secret }));
    const exp = Math.floor(Date.now() / 1000) + 60;
    const forged = await forgeSigned(secret, "oidc", JSON.stringify({ v: { state: "a", verifier: "b" }, exp }));
    expect(await cookie.unseal(forged)).toEqual({ state: "a", verifier: "b" });
  });

  it("rejects a MAC of the wrong length", async () => {
    const cookie = sealedCookie("oidc", options());
    const [tag, payload] = (await cookie.seal(makeState())).split(".") as [string, string, string];
    expect(await cookie.unseal(`${tag}.${payload}.${base64UrlEncode(randomBytes(16))}`)).toBeNull();
  });
});

describe("sealedCookie (encrypted) internals", () => {
  it("hides the payload and uses a fresh IV per seal", async () => {
    const cookie = sealedCookie("oidc", options({ encrypt: true }));
    const value = makeState();
    const first = await cookie.seal(value);
    const second = await cookie.seal(value);
    expect(first).not.toBe(second);
    const [, iv, ciphertext] = first.split(".") as [string, string, string];
    expect(base64UrlDecode(iv)?.length).toBe(12);
    expect(first).not.toContain(value.state);
    expect(new TextDecoder("utf-8", { fatal: false }).decode(base64UrlDecode(ciphertext) ?? new Uint8Array())).not.toContain(
      value.state,
    );
  });

  it("rejects an IV of the wrong length", async () => {
    const cookie = sealedCookie("oidc", options({ encrypt: true }));
    const [tag, , ciphertext] = (await cookie.seal(makeState())).split(".") as [string, string, string];
    expect(await cookie.unseal(`${tag}.${base64UrlEncode(randomBytes(16))}.${ciphertext}`)).toBeNull();
  });
});
