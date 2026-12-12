export interface SafeRedirectOptions {
  fallback?: string;
  /** Path prefixes never allowed as destinations (matched per segment, case-insensitively). */
  disallowPrefixes?: readonly string[];
}

const MAX_REDIRECT_LENGTH = 2048;
const BASE = "https://redirect.invalid";
// Raw input: C0, space, DEL, C1, Unicode line/paragraph separators.
const RAW_FORBIDDEN_RE = /[\u0000-\u0020\u007F-\u009F\u2028\u2029]/;
// Decoded path: same minus plain space (an encoded space is a legitimate path char).
const DECODED_FORBIDDEN_RE = /[\u0000-\u001F\u007F-\u009F\u2028\u2029]/;

function badShape(value: string): boolean {
  return !value.startsWith("/") || value.startsWith("//") || value.startsWith("/\\") || value.includes("\\");
}

/** Repeatedly percent-decodes (max 3 rounds); `null` if malformed. */
function decodedForms(value: string): string[] | null {
  const forms = [value];
  let current = value;
  for (let i = 0; i < 3; i += 1) {
    let next: string;
    try {
      next = decodeURIComponent(current);
    } catch {
      return null;
    }
    if (next === current) break;
    forms.push(next);
    current = next;
  }
  return forms;
}

function hasDisallowedPrefix(pathname: string, prefixes: readonly string[]): boolean {
  const lower = pathname.toLowerCase();
  return prefixes.some((raw) => {
    const prefix = raw.toLowerCase().replace(/\/+$/, "");
    return lower === prefix || lower.startsWith(`${prefix}/`);
  });
}

/**
 * Sanitizes a post-login / `?next=` destination. Accepts only same-site
 * relative paths starting with a single `/`. Rejects protocol-relative
 * (`//`, `/\`), backslashes, control characters, percent-encoded variants of
 * those in the path, absolute URLs / schemes, dot-segment tricks that
 * normalize into `//`, and paths under `disallowPrefixes` (default `/api`).
 */
export function safeRedirectPath(next: unknown, opts: SafeRedirectOptions = {}): string {
  const fallback = opts.fallback ?? "/";
  const disallow = opts.disallowPrefixes ?? ["/api"];
  if (typeof next !== "string" || next.length === 0 || next.length > MAX_REDIRECT_LENGTH) return fallback;
  if (badShape(next) || RAW_FORBIDDEN_RE.test(next)) return fallback;

  let parsed: URL;
  try {
    parsed = new URL(next, BASE);
  } catch {
    return fallback;
  }
  if (parsed.origin !== BASE || parsed.username !== "" || parsed.password !== "") return fallback;

  const result = `${parsed.pathname}${parsed.search}${parsed.hash}`;
  if (badShape(result) || RAW_FORBIDDEN_RE.test(result)) return fallback;

  const pathForms = decodedForms(parsed.pathname);
  if (pathForms === null) return fallback;
  for (const form of pathForms) {
    if (badShape(form) || DECODED_FORBIDDEN_RE.test(form)) return fallback;
    let normalized: string;
    try {
      normalized = new URL(form, BASE).pathname;
    } catch {
      return fallback;
    }
    if (badShape(normalized)) return fallback;
    if (hasDisallowedPrefix(form, disallow) || hasDisallowedPrefix(normalized, disallow)) return fallback;
  }
  return result;
}
