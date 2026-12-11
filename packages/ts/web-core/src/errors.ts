import { CORRELATION_HEADER, CORRELATION_ID_PATTERN } from "./headers.js";

/** Wire shape of every API error (ADR-0005). */
export interface ApiErrorEnvelope {
  error: {
    error_code: string;
    message: string;
    details?: Record<string, unknown>;
    correlation_id?: string | null;
  };
}

export interface ApiErrorInit {
  status: number;
  errorCode: string;
  message: string;
  details?: Readonly<Record<string, unknown>>;
  correlationId?: string | null;
  /** Seconds from `Retry-After`, when the server sent one. */
  retryAfterSeconds?: number | null;
  cause?: unknown;
}

/**
 * Typed API failure. `message` is user-safe: it is either the server's envelope message
 * (which the backend guarantees is safe to show) or a generic client-side message.
 * Raw response bodies are never copied into it.
 *
 * Transport failures use `status: 0` with `NETWORK_ERROR` or `TIMEOUT`; a success response
 * whose body is not JSON raises `INVALID_RESPONSE` with the HTTP status.
 */
export class ApiError extends Error {
  override readonly name = "ApiError";
  readonly status: number;
  readonly errorCode: string;
  readonly details: Readonly<Record<string, unknown>>;
  readonly correlationId: string | null;
  readonly retryAfterSeconds: number | null;

  constructor(init: ApiErrorInit) {
    super(init.message, init.cause === undefined ? undefined : { cause: init.cause });
    this.status = init.status;
    this.errorCode = init.errorCode;
    this.details = Object.freeze({ ...(init.details ?? {}) });
    this.correlationId = init.correlationId ?? null;
    this.retryAfterSeconds = init.retryAfterSeconds ?? null;
  }
}

/**
 * True for {@link ApiError} instances, including ones created by a duplicate copy of this
 * package (bundlers occasionally ship two), which defeat a plain `instanceof`.
 */
export function isApiError(value: unknown): value is ApiError {
  if (value instanceof ApiError) return true;
  if (!(value instanceof Error) || value.name !== "ApiError") return false;
  const candidate = value as Partial<Record<keyof ApiError, unknown>>;
  return typeof candidate.status === "number" && typeof candidate.errorCode === "string";
}

const ERROR_CODE_PATTERN = /^[A-Za-z0-9_.:-]{1,64}$/;
const MAX_MESSAGE_LENGTH = 500;

function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return false;
  const proto: unknown = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

function safeCorrelationId(value: unknown): string | null {
  return typeof value === "string" && CORRELATION_ID_PATTERN.test(value) ? value : null;
}

/**
 * Parse `Retry-After` (delta-seconds or HTTP-date) into whole seconds.
 * Anything else, including negative or fractional numbers, yields `null`.
 */
export function parseRetryAfter(raw: string | null, now: number = Date.now()): number | null {
  if (raw === null) return null;
  const trimmed = raw.trim();
  if (trimmed === "") return null;
  if (/^\d+$/.test(trimmed)) return Number.parseInt(trimmed, 10);
  // HTTP-dates always name the day and month; `Date.parse` alone would accept "-5" as a year.
  if (!/^[A-Za-z]{3},? /.test(trimmed)) return null;
  const at = Date.parse(trimmed);
  if (Number.isNaN(at)) return null;
  return Math.max(0, Math.ceil((at - now) / 1000));
}

type ValidationItem = { loc: (string | number)[]; msg: string; type: string };

/** Legacy FastAPI `{"detail": [...]}` items, reduced to fields that never carry input values. */
function legacyValidationItems(detail: unknown): ValidationItem[] | null {
  if (!Array.isArray(detail)) return null;
  const items: ValidationItem[] = [];
  for (const entry of detail) {
    if (!isPlainObject(entry) || typeof entry["msg"] !== "string") continue;
    const loc = Array.isArray(entry["loc"])
      ? entry["loc"].filter((s): s is string | number => typeof s === "string" || typeof s === "number")
      : [];
    items.push({ loc, msg: entry["msg"], type: typeof entry["type"] === "string" ? entry["type"] : "" });
  }
  return items;
}

/** Generic message used whenever the body is not a well-formed envelope. */
export function genericErrorMessage(status: number): string {
  return `Request failed (HTTP ${String(status)}).`;
}

/**
 * Build an {@link ApiError} from a status, headers and the raw response text.
 * Only envelope fields are trusted; anything else becomes a generic `HTTP_<status>` error.
 */
export function apiErrorFromBody(status: number, headers: Headers, text: string): ApiError {
  const headerCorrelation = safeCorrelationId(headers.get(CORRELATION_HEADER));
  const retryAfterSeconds = parseRetryAfter(headers.get("Retry-After"));

  let parsed: unknown = undefined;
  if (text.trim() !== "") {
    try {
      parsed = JSON.parse(text) as unknown;
    } catch {
      parsed = undefined;
    }
  }

  if (isPlainObject(parsed) && isPlainObject(parsed["error"])) {
    const envelope = parsed["error"];
    const code = envelope["error_code"];
    if (typeof code === "string" && ERROR_CODE_PATTERN.test(code)) {
      const message =
        typeof envelope["message"] === "string" && envelope["message"].trim() !== ""
          ? envelope["message"].slice(0, MAX_MESSAGE_LENGTH)
          : genericErrorMessage(status);
      return new ApiError({
        status,
        errorCode: code,
        message,
        details: isPlainObject(envelope["details"]) ? envelope["details"] : {},
        correlationId: safeCorrelationId(envelope["correlation_id"]) ?? headerCorrelation,
        retryAfterSeconds,
      });
    }
  }

  const legacy = isPlainObject(parsed) ? legacyValidationItems(parsed["detail"]) : null;
  return new ApiError({
    status,
    errorCode: `HTTP_${String(status)}`,
    message: genericErrorMessage(status),
    details: legacy ? { errors: legacy } : {},
    correlationId: headerCorrelation,
    retryAfterSeconds,
  });
}

/** Consume a failed `Response` into an {@link ApiError}. */
export async function apiErrorFromResponse(response: Response): Promise<ApiError> {
  let text = "";
  try {
    text = await response.text();
  } catch {
    text = "";
  }
  return apiErrorFromBody(response.status, response.headers, text);
}
