/** Header carrying the client-generated key that makes an unsafe request replay-safe. */
export const IDEMPOTENCY_HEADER = "Idempotency-Key";

/** Header linking a request/response pair to server logs. */
export const CORRELATION_HEADER = "X-Correlation-ID";

/** Same-origin signal header; cookie CSRF middleware rejects unsafe requests without it. */
export const REQUESTED_WITH_HEADER = "X-Requested-With";

export const REQUESTED_WITH_VALUE = "XMLHttpRequest";

/** Mirrors the backend key pattern; anything else is rejected before it reaches the wire. */
export const IDEMPOTENCY_KEY_PATTERN = /^[A-Za-z0-9._:-]{8,128}$/;

/** Mirrors the backend correlation id pattern; ids outside it are treated as absent. */
export const CORRELATION_ID_PATTERN = /^[A-Za-z0-9._-]{8,128}$/;
