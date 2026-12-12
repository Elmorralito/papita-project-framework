import { assertCspSources } from "./csp.js";

export interface SecurityHeadersOptions {
  /** `Strict-Transport-Security: max-age=63072000; includeSubDomains`. Default `true`. */
  hsts?: boolean;
  /** Appends `; preload` (only after submitting the domain to the preload list). Default `false`. */
  hstsPreload?: boolean;
  /** Must match `CspOptions.extraConnectSrc` so the two policies agree. */
  extraConnectSrc?: readonly string[];
  /**
   * Adds a baseline CSP without `script-src`/`style-src` (so it never fights
   * the per-request nonce CSP) that still protects responses the proxy
   * matcher skips. Default `true`.
   */
  baselineCsp?: boolean;
}

export interface HeaderEntry {
  key: string;
  value: string;
}

/** Static headers for `next.config.ts` `headers()`. */
export function securityHeaders(opts: SecurityHeadersOptions = {}): HeaderEntry[] {
  const out: HeaderEntry[] = [
    { key: "X-Content-Type-Options", value: "nosniff" },
    { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
    { key: "X-Frame-Options", value: "DENY" },
    { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=(), payment=(), usb=()" },
    { key: "Cross-Origin-Opener-Policy", value: "same-origin" },
  ];
  if (opts.hsts !== false) {
    out.push({
      key: "Strict-Transport-Security",
      value: `max-age=63072000; includeSubDomains${opts.hstsPreload === true ? "; preload" : ""}`,
    });
  }
  if (opts.baselineCsp !== false) {
    const connect = ["'self'", ...assertCspSources(opts.extraConnectSrc ?? [], "connect-src")].join(" ");
    out.push({
      key: "Content-Security-Policy",
      value: `object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; connect-src ${connect}`,
    });
  }
  return out;
}
