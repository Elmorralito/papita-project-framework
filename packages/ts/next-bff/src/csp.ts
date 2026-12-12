import { readEnv } from "./constants.js";
import { randomToken } from "./crypto.js";

export interface CspOptions {
  /** Extra `connect-src` sources, e.g. `https://telemetry.example.com` or `wss://app.example.com`. */
  extraConnectSrc?: readonly string[];
  extraImgSrc?: readonly string[];
  extraFontSrc?: readonly string[];
  extraStyleSrc?: readonly string[];
  /** Adds `style-src-attr 'unsafe-inline'` for SSR'd `style="..."` attributes. Scripts stay strict. */
  allowInlineStyleAttributes?: boolean;
  /** Default `true`. */
  upgradeInsecureRequests?: boolean;
  /** Reporting API group name (`report-to <group>`); pair with a `Reporting-Endpoints` header. */
  reportTo?: string;
  /**
   * Adds `'unsafe-eval'` to `script-src` (needed by the Next.js dev server).
   * Ignored unless `NODE_ENV === "development"`.
   */
  developmentEval?: boolean;
}

const HOST_SOURCE_RE = /^(?:https?|wss?):\/\/(?:\*\.)?[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*(?::\d{1,5})?(?:\/[A-Za-z0-9._~/-]*)?$/;
const SCHEME_SOURCE_RE = /^(?:https|wss|data|blob):$/;
const NONCE_RE = /^[A-Za-z0-9+/_-]{16,}={0,2}$/;
const REPORT_GROUP_RE = /^[A-Za-z0-9_-]{1,64}$/;

/** Validates extra CSP sources: host or scheme sources only, never keywords like `'unsafe-inline'` or `*`. */
export function assertCspSources(sources: readonly string[], directive: string): readonly string[] {
  for (const source of sources) {
    if (!HOST_SOURCE_RE.test(source) && !SCHEME_SOURCE_RE.test(source)) {
      throw new TypeError(`CSP ${directive}: unsupported source expression`);
    }
  }
  return sources;
}

/** 128-bit base64url nonce. */
export function generateNonce(): string {
  return randomToken(16);
}

/** Nonce-based strict CSP. Deterministic for a given nonce, options and `NODE_ENV`. */
export function buildCsp(nonce: string, opts: CspOptions = {}): string {
  if (!NONCE_RE.test(nonce)) throw new TypeError("buildCsp: invalid nonce");
  const join = (base: string[], extra: readonly string[] | undefined, directive: string) =>
    [...base, ...assertCspSources(extra ?? [], directive)].join(" ");

  const script = ["'self'", `'nonce-${nonce}'`, "'strict-dynamic'"];
  if (opts.developmentEval === true && readEnv("NODE_ENV") === "development") script.push("'unsafe-eval'");

  const directives = [
    "default-src 'self'",
    `script-src ${script.join(" ")}`,
    `style-src ${join(["'self'", `'nonce-${nonce}'`], opts.extraStyleSrc, "style-src")}`,
  ];
  if (opts.allowInlineStyleAttributes === true) directives.push("style-src-attr 'unsafe-inline'");
  directives.push(
    "object-src 'none'",
    "base-uri 'none'",
    "frame-ancestors 'none'",
    "form-action 'self'",
    `img-src ${join(["'self'", "data:", "blob:"], opts.extraImgSrc, "img-src")}`,
    `font-src ${join(["'self'"], opts.extraFontSrc, "font-src")}`,
    `connect-src ${join(["'self'"], opts.extraConnectSrc, "connect-src")}`,
  );
  if (opts.reportTo !== undefined) {
    if (!REPORT_GROUP_RE.test(opts.reportTo)) throw new TypeError("buildCsp: invalid reportTo group");
    directives.push(`report-to ${opts.reportTo}`);
  }
  if (opts.upgradeInsecureRequests !== false) directives.push("upgrade-insecure-requests");
  return directives.join("; ");
}
