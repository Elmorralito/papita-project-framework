import { CORRELATION_HEADER } from "./constants.js";

export interface ErrorEnvelope {
  error: {
    error_code: string;
    message: string;
    details: null;
    correlation_id: string;
  };
}

/** Same pattern as `CORRELATION_ID_PATTERN` in `@papita/web-core` and the backend. */
const CORRELATION_RE = /^[A-Za-z0-9._-]{8,128}$/;

/** True for 8-128 chars of `[A-Za-z0-9._-]`. */
export function isValidCorrelationId(value: string | null | undefined): value is string {
  return typeof value === "string" && CORRELATION_RE.test(value);
}

/** Reuses a well-formed incoming correlation id, otherwise mints a UUID. */
export function resolveCorrelationId(request: Request): string {
  const incoming = request.headers.get(CORRELATION_HEADER);
  return isValidCorrelationId(incoming) ? incoming : crypto.randomUUID();
}

/** JSON error envelope response; never cacheable. */
export function errorResponse(
  status: number,
  errorCode: string,
  message: string,
  correlationId: string,
  extraHeaders?: HeadersInit,
): Response {
  const body: ErrorEnvelope = {
    error: { error_code: errorCode, message, details: null, correlation_id: correlationId },
  };
  const headers = new Headers(extraHeaders);
  headers.set("Content-Type", "application/json; charset=utf-8");
  headers.set("Cache-Control", "no-store");
  headers.set("X-Content-Type-Options", "nosniff");
  headers.set(CORRELATION_HEADER, correlationId);
  return new Response(JSON.stringify(body), { status, headers });
}
