const BASE64URL_RE = /^[A-Za-z0-9_-]*$/;

export const utf8Encoder = new TextEncoder();
export const utf8Decoder = new TextDecoder("utf-8", { fatal: true });

/** Encodes bytes as unpadded base64url (RFC 4648 §5). Runs on Node and Edge. */
export function base64UrlEncode(bytes: Uint8Array): string {
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/** Strict unpadded base64url decoder. Returns `null` for any malformed input. */
export function base64UrlDecode(value: string): Uint8Array<ArrayBuffer> | null {
  if (!BASE64URL_RE.test(value) || value.length % 4 === 1) return null;
  const padded = value.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (value.length % 4)) % 4);
  let binary: string;
  try {
    binary = atob(padded);
  } catch {
    return null;
  }
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) out[i] = binary.charCodeAt(i);
  // Reject non-canonical encodings (stray low bits in the last symbol).
  if (base64UrlEncode(out) !== value) return null;
  return out;
}
