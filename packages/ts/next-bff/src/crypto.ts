import { base64UrlEncode, utf8Encoder } from "./encoding.js";

const MIN_TOKEN_BYTES = 16;
const MAX_TOKEN_BYTES = 1024;

/**
 * Cryptographically random base64url token. `bytes` must be an integer in
 * [16, 1024]; anything weaker is rejected rather than silently accepted.
 */
export function randomToken(bytes = 32): string {
  if (!Number.isInteger(bytes) || bytes < MIN_TOKEN_BYTES || bytes > MAX_TOKEN_BYTES) {
    throw new RangeError(`randomToken: bytes must be an integer in [${MIN_TOKEN_BYTES}, ${MAX_TOKEN_BYTES}]`);
  }
  return base64UrlEncode(crypto.getRandomValues(new Uint8Array(bytes)));
}

/**
 * Constant-time equality for strings (compared as UTF-8) or byte arrays.
 * Runtime depends only on the longer input's length, never on where the
 * first difference is. Two empty inputs are equal; callers comparing
 * secrets must reject empty values themselves.
 */
export function timingSafeEqual(a: string | Uint8Array, b: string | Uint8Array): boolean {
  const left = typeof a === "string" ? utf8Encoder.encode(a) : a;
  const right = typeof b === "string" ? utf8Encoder.encode(b) : b;
  const length = Math.max(left.length, right.length);
  let diff = left.length ^ right.length;
  for (let i = 0; i < length; i += 1) {
    diff |= (left[i] ?? 0) ^ (right[i] ?? 0);
  }
  return diff === 0;
}

export interface PkcePair {
  verifier: string;
  challenge: string;
  method: "S256";
}

/** RFC 7636 S256 challenge for a verifier. */
export async function pkceChallenge(verifier: string): Promise<string> {
  if (!/^[A-Za-z0-9._~-]{43,128}$/.test(verifier)) {
    throw new TypeError("pkceChallenge: verifier must be 43-128 unreserved characters (RFC 7636 §4.1)");
  }
  const digest = await crypto.subtle.digest("SHA-256", utf8Encoder.encode(verifier));
  return base64UrlEncode(new Uint8Array(digest));
}

/** Fresh PKCE pair: 32 random bytes (43-char verifier) and its S256 challenge. */
export async function pkce(): Promise<PkcePair> {
  const verifier = randomToken(32);
  return { verifier, challenge: await pkceChallenge(verifier), method: "S256" };
}
