import { vi } from "vitest";

export const APP_ORIGIN = "https://app.example.com";
export const UPSTREAM_ORIGIN = "http://api.example.internal:8000";
export const SESSION_COOKIE = "__Host-session";

export function randomBytes(length: number): Uint8Array<ArrayBuffer> {
  const out = new Uint8Array(length);
  for (let offset = 0; offset < length; offset += 65_536) {
    crypto.getRandomValues(out.subarray(offset, Math.min(length, offset + 65_536)));
  }
  return out;
}

/** Runtime-generated secret string (hex), never a literal. */
export function randomSecret(bytes = 32): string {
  return Array.from(randomBytes(bytes), (b) => b.toString(16).padStart(2, "0")).join("");
}

export function randomIdempotencyKey(): string {
  return crypto.randomUUID();
}

export interface RecordedCall {
  url: URL;
  init: RequestInit;
  headers: Headers;
  body: Uint8Array | null;
}

/** Fake fetch that records calls and answers with `respond()`. */
export function fakeFetch(respond: (call: RecordedCall) => Response | Promise<Response> = () => new Response("{}")) {
  const calls: RecordedCall[] = [];
  const fn = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = new URL(input instanceof Request ? input.url : input.toString());
    const raw = init.body;
    const body = raw === undefined || raw === null ? null : new Uint8Array(raw as Uint8Array);
    const call: RecordedCall = { url, init, headers: new Headers(init.headers), body };
    calls.push(call);
    return respond(call);
  });
  return { fetch: fn as unknown as typeof fetch, calls, fn };
}

export interface RequestOptions {
  method?: string;
  headers?: Record<string, string>;
  body?: BodyInit;
  token?: string | null;
  query?: string;
}

/** Same-origin browser-like request to the BFF mount path. */
export function bffRequest(path: string, opts: RequestOptions = {}): Request {
  const method = opts.method ?? "GET";
  const headers = new Headers(opts.headers);
  const token = opts.token === undefined ? "tok" + randomSecret(8) : opts.token;
  if (token !== null && !headers.has("cookie")) headers.set("cookie", `${SESSION_COOKIE}=${token}`);
  const init: RequestInit & { duplex?: "half" } = { method, headers };
  if (opts.body !== undefined) {
    init.body = opts.body;
    if (opts.body instanceof ReadableStream) init.duplex = "half";
  }
  return new Request(`${APP_ORIGIN}/api/proxy/${path}${opts.query ?? ""}`, init);
}

/**
 * Wraps a Request so selected properties report other values (e.g. methods
 * the Request constructor forbids, or a declared Content-Length).
 */
export function overrideRequest(request: Request, overrides: { method?: string; headers?: Headers }): Request {
  return new Proxy(request, {
    get(target, prop) {
      if (prop === "method" && overrides.method !== undefined) return overrides.method;
      if (prop === "headers" && overrides.headers !== undefined) return overrides.headers;
      const value: unknown = Reflect.get(target, prop, target);
      return typeof value === "function" ? (value as (...args: unknown[]) => unknown).bind(target) : value;
    },
  });
}

export function sameOriginHeaders(extra: Record<string, string> = {}): Record<string, string> {
  return {
    "sec-fetch-site": "same-origin",
    origin: APP_ORIGIN,
    "content-type": "application/json",
    "idempotency-key": randomIdempotencyKey(),
    ...extra,
  };
}

export async function envelope(response: Response) {
  return (await response.json()) as {
    error: { error_code: string; message: string; details: null; correlation_id: string };
  };
}
