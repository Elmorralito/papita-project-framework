import { hasSecurePrefix, readCookie, resolveSecure, serializeCookie, type SameSite } from "./cookies.js";
import { timingSafeEqual } from "./crypto.js";
import { base64UrlDecode, base64UrlEncode, utf8Decoder, utf8Encoder } from "./encoding.js";

export type SecretInput = string | Uint8Array;

export interface SealedCookieOptions<T> {
  /** At least 32 bytes (UTF-8 for strings). Use e.g. `randomToken(32)` output. */
  secret: SecretInput;
  /** Older secrets still accepted by `unseal` (rotation). Never used to seal. */
  previousSecrets?: readonly SecretInput[];
  /** Lifetime embedded as `exp`; also the cookie Max-Age. Integer in [1, 400 days]. */
  maxAgeSeconds: number;
  /** Validates the decoded payload shape; `seal` also refuses values failing it. */
  guard: (value: unknown) => value is T;
  /** `true` -> AES-256-GCM (confidential + authenticated); default HMAC-SHA256 signed only. */
  encrypt?: boolean;
  /** Clock override for tests, in milliseconds. */
  now?: () => number;
}

export interface SealedCookieAttributes {
  path?: string;
  /** Default `Lax` so the cookie survives the top-level redirect back from an OIDC provider. */
  sameSite?: SameSite;
  secure?: boolean;
}

export interface SealedCookie<T> {
  readonly name: string;
  readonly maxAgeSeconds: number;
  seal(value: T): Promise<string>;
  /** Never throws on bad input: tampered, expired, malformed or wrong-shape -> `null`. */
  unseal(raw: string | null | undefined): Promise<T | null>;
  read(request: Request): Promise<T | null>;
  setCookie(headers: Headers, value: T, attrs?: SealedCookieAttributes): Promise<void>;
  clearCookie(headers: Headers, attrs?: SealedCookieAttributes): void;
}

const MIN_SECRET_BYTES = 32;
const MAX_SEALED_LENGTH = 4096;
const MAX_AGE_CAP = 60 * 60 * 24 * 400;
const HKDF_SALT = utf8Encoder.encode("papita-next-bff/sealed-cookie/v1");
const SIGNED_TAG = "s1";
const ENCRYPTED_TAG = "e1";
const IV_BYTES = 12;

interface KeySet {
  mac: Promise<CryptoKey>;
  enc: Promise<CryptoKey>;
}

function secretBytes(secret: SecretInput): Uint8Array<ArrayBuffer> {
  const bytes = typeof secret === "string" ? utf8Encoder.encode(secret) : new Uint8Array(secret);
  if (bytes.length < MIN_SECRET_BYTES) {
    throw new RangeError(`sealedCookie: secret must be at least ${MIN_SECRET_BYTES} bytes`);
  }
  return bytes;
}

function deriveKeys(secret: Uint8Array<ArrayBuffer>, name: string): KeySet {
  const base = crypto.subtle.importKey("raw", secret, "HKDF", false, ["deriveKey"]);
  const derive = (info: string, algorithm: HmacImportParams | AesKeyAlgorithm, usages: KeyUsage[]) =>
    base.then((key) =>
      crypto.subtle.deriveKey(
        { name: "HKDF", hash: "SHA-256", salt: HKDF_SALT, info: utf8Encoder.encode(info) },
        key,
        algorithm,
        false,
        usages,
      ),
    );
  return {
    mac: derive(`mac:${name}`, { name: "HMAC", hash: "SHA-256", length: 256 }, ["sign"]),
    enc: derive(`enc:${name}`, { name: "AES-GCM", length: 256 }, ["encrypt", "decrypt"]),
  };
}

async function hmac(key: CryptoKey, data: string): Promise<Uint8Array> {
  return new Uint8Array(await crypto.subtle.sign("HMAC", key, utf8Encoder.encode(data)));
}

/**
 * Tamper-proof, expiring cookie payloads (OAuth/OIDC transaction state,
 * short-lived selections). Keys are derived per cookie name with HKDF, so a
 * value sealed for one cookie never validates as another.
 */
export function sealedCookie<T>(name: string, opts: SealedCookieOptions<T>): SealedCookie<T> {
  if (!/^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/.test(name)) throw new TypeError("sealedCookie: invalid cookie name");
  if (!Number.isInteger(opts.maxAgeSeconds) || opts.maxAgeSeconds < 1 || opts.maxAgeSeconds > MAX_AGE_CAP) {
    throw new RangeError("sealedCookie: maxAgeSeconds must be an integer in [1, 34560000]");
  }
  if (typeof opts.guard !== "function") throw new TypeError("sealedCookie: guard is required");

  const keySets = [opts.secret, ...(opts.previousSecrets ?? [])].map((s) => deriveKeys(secretBytes(s), name));
  const current = keySets[0] as KeySet;
  const encrypt = opts.encrypt === true;
  const now = opts.now ?? Date.now;
  const maxAge = opts.maxAgeSeconds;
  const aad = utf8Encoder.encode(`${ENCRYPTED_TAG}.${name}`);

  function decodePayload(json: Uint8Array): T | null {
    let parsed: unknown;
    try {
      parsed = JSON.parse(utf8Decoder.decode(json));
    } catch {
      return null;
    }
    if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) return null;
    const record = parsed as { v?: unknown; exp?: unknown };
    const nowSeconds = Math.floor(now() / 1000);
    if (typeof record.exp !== "number" || !Number.isInteger(record.exp)) return null;
    if (record.exp <= nowSeconds || record.exp - nowSeconds > maxAge) return null;
    return opts.guard(record.v) ? record.v : null;
  }

  async function seal(value: T): Promise<string> {
    if (!opts.guard(value)) throw new TypeError("sealedCookie: value does not satisfy guard");
    const exp = Math.floor(now() / 1000) + maxAge;
    const json = utf8Encoder.encode(JSON.stringify({ v: value, exp }));
    let sealed: string;
    if (encrypt) {
      const iv = crypto.getRandomValues(new Uint8Array(IV_BYTES));
      const ct = await crypto.subtle.encrypt({ name: "AES-GCM", iv, additionalData: aad }, await current.enc, json);
      sealed = `${ENCRYPTED_TAG}.${base64UrlEncode(iv)}.${base64UrlEncode(new Uint8Array(ct))}`;
    } else {
      const payload = base64UrlEncode(json);
      const mac = await hmac(await current.mac, `${SIGNED_TAG}.${payload}`);
      sealed = `${SIGNED_TAG}.${payload}.${base64UrlEncode(mac)}`;
    }
    if (sealed.length > MAX_SEALED_LENGTH - name.length - 1) {
      throw new RangeError("sealedCookie: sealed value exceeds cookie size limit");
    }
    return sealed;
  }

  async function unseal(raw: string | null | undefined): Promise<T | null> {
    if (typeof raw !== "string" || raw.length === 0 || raw.length > MAX_SEALED_LENGTH) return null;
    const parts = raw.split(".");
    if (parts.length !== 3) return null;
    const [tag, first, second] = parts as [string, string, string];
    try {
      if (encrypt) {
        if (tag !== ENCRYPTED_TAG) return null;
        const iv = base64UrlDecode(first);
        const ct = base64UrlDecode(second);
        if (iv === null || iv.length !== IV_BYTES || ct === null) return null;
        for (const keys of keySets) {
          try {
            const plain = await crypto.subtle.decrypt(
              { name: "AES-GCM", iv, additionalData: aad },
              await keys.enc,
              ct,
            );
            return decodePayload(new Uint8Array(plain));
          } catch {
            // Wrong key or tampered ciphertext: try the next key.
          }
        }
        return null;
      }
      if (tag !== SIGNED_TAG) return null;
      const json = base64UrlDecode(first);
      const mac = base64UrlDecode(second);
      if (json === null || mac === null || mac.length !== 32) return null;
      for (const keys of keySets) {
        const expected = await hmac(await keys.mac, `${SIGNED_TAG}.${first}`);
        if (timingSafeEqual(mac, expected)) return decodePayload(json);
      }
      return null;
    } catch {
      return null;
    }
  }

  function attrs(extra: SealedCookieAttributes | undefined) {
    return {
      path: extra?.path ?? "/",
      httpOnly: true,
      secure: resolveSecure(extra?.secure) || hasSecurePrefix(name),
      sameSite: extra?.sameSite ?? "Lax",
    } as const;
  }

  return {
    name,
    maxAgeSeconds: maxAge,
    seal,
    unseal,
    read: (request) => unseal(readCookie(request, name)),
    async setCookie(headers, value, extra) {
      headers.append("Set-Cookie", serializeCookie(name, await seal(value), { ...attrs(extra), maxAge }));
    },
    clearCookie(headers, extra) {
      headers.append("Set-Cookie", serializeCookie(name, "", { ...attrs(extra), maxAge: 0, expires: new Date(0) }));
    },
  };
}
