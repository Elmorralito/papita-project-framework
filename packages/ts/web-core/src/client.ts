import { filenameFromContentDisposition, sanitizeFilename } from "./content-disposition.js";
import { ApiError, apiErrorFromResponse, isApiError } from "./errors.js";
import {
  CORRELATION_HEADER,
  CORRELATION_ID_PATTERN,
  IDEMPOTENCY_HEADER,
  REQUESTED_WITH_HEADER,
  REQUESTED_WITH_VALUE,
} from "./headers.js";
import { isValidIdempotencyKey } from "./idempotency.js";

export type FetchLike = (input: string, init: RequestInit) => Promise<Response>;

export type QueryValue = string | number | boolean | null | undefined;
export type QueryParams = Readonly<Record<string, QueryValue | readonly QueryValue[]>>;

export interface ApiClientOptions {
  /** Prefix for every request path: `/api`, or an absolute origin such as `https://api.example.com/v1`. */
  baseUrl: string;
  /** Fetch implementation. Defaults to `globalThis.fetch`. */
  fetch?: FetchLike;
  /**
   * Optional single-flight session refresh invoked on a 401 unless `skipAuthRefresh` is set.
   * Any request made by this callback against the same client MUST pass `skipAuthRefresh: true`.
   * Returning `true` retries the request once (with the same `idempotencyKey`); `false` or a
   * rejection falls through to `onUnauthorized` and rethrows the `ApiError`.
   */
  refreshSession?: (error: ApiError) => Promise<boolean>;
  /** Called (once per response) when the server answers 401 (or after refresh fails), before the error is thrown. */
  onUnauthorized?: (error: ApiError) => void;
  /** Extra headers for every request; a function is evaluated per request. */
  headers?: HeadersInit | (() => HeadersInit);
  /** Per-request timeout in milliseconds. Defaults to 30 000; `0` disables it. */
  timeoutMs?: number;
}

export interface RequestOptions {
  query?: QueryParams;
  headers?: HeadersInit;
  signal?: AbortSignal;
  timeoutMs?: number;
  /** Skip `refreshSession` and retry on 401 (use on login/refresh endpoints). */
  skipAuthRefresh?: boolean;
}

export interface MutationOptions extends RequestOptions {
  /** Required for every unsafe method. Create it once per logical submit (see `withIdempotency`). */
  idempotencyKey: string;
}

export interface DeleteOptions extends MutationOptions {
  body?: unknown;
}

export type DownloadOptions = RequestOptions & {
  /** Used when the response has no usable `Content-Disposition` filename. Defaults to `download`. */
  fallbackFilename?: string;
} & ({ method?: "GET" } | { method: "POST"; body?: unknown; idempotencyKey: string });

export type StreamOptions = RequestOptions & {
  /** Accept header for streaming responses. Defaults to `text/event-stream`. */
  accept?: string;
} & ({ method?: "GET" } | { method: "POST"; body?: unknown; idempotencyKey: string });

export interface DownloadResult {
  blob: Blob;
  filename: string;
  contentType: string | null;
}

export interface ApiClient {
  get<T = unknown>(path: string, options?: RequestOptions): Promise<T>;
  post<T = unknown>(path: string, body: unknown, options: MutationOptions): Promise<T>;
  put<T = unknown>(path: string, body: unknown, options: MutationOptions): Promise<T>;
  patch<T = unknown>(path: string, body: unknown, options: MutationOptions): Promise<T>;
  delete<T = unknown>(path: string, options: DeleteOptions): Promise<T>;
  download(path: string, options?: DownloadOptions): Promise<DownloadResult>;
  /** Opens a streaming HTTP response (`timeoutMs` guards connection establishment only). */
  stream(path: string, options?: StreamOptions): Promise<Response>;
}

const DEFAULT_TIMEOUT_MS = 30_000;
/** Largest delay `setTimeout` honours; larger values fire after ~1 ms. */
const MAX_TIMEOUT_MS = 2_147_483_647;
const RESERVED_HEADERS = [REQUESTED_WITH_HEADER, IDEMPOTENCY_HEADER];

function checkTimeout(value: unknown, label: string): number {
  if (typeof value !== "number" || !(value === 0 || (value >= 1 && value <= MAX_TIMEOUT_MS))) {
    throw new RangeError(`${label}: timeoutMs must be 0 (disabled) or between 1 and ${String(MAX_TIMEOUT_MS)}.`);
  }
  return value;
}

/**
 * Tagged template that percent-encodes every interpolated value as a single path segment.
 *
 * @example
 * api.get(apiPath`/items/${id}/children`);
 */
export function apiPath(strings: TemplateStringsArray, ...values: readonly (string | number)[]): string {
  let out = strings[0] ?? "";
  values.forEach((value, i) => {
    out += encodeURIComponent(String(value)) + (strings[i + 1] ?? "");
  });
  return out;
}

function safeDecode(segment: string): string {
  try {
    return decodeURIComponent(segment);
  } catch {
    return segment;
  }
}

function buildUrl(baseUrl: string, path: string, query: QueryParams | undefined): string {
  if (typeof path !== "string" || path.trim() === "") {
    throw new TypeError("ApiClient: path must be a non-empty string.");
  }
  if (/^[A-Za-z][A-Za-z0-9+.-]*:/.test(path) || path.startsWith("//") || path.includes("\\")) {
    throw new TypeError("ApiClient: path must be relative to baseUrl.");
  }
  const withoutHash = path.split("#", 1)[0]!;
  const queryIndex = withoutHash.indexOf("?");
  const pathname = queryIndex < 0 ? withoutHash : withoutHash.slice(0, queryIndex);
  const existing = queryIndex < 0 ? "" : withoutHash.slice(queryIndex + 1);
  for (const segment of pathname.split("/")) {
    const decoded = safeDecode(segment);
    if (decoded === "." || decoded === "..") {
      throw new TypeError("ApiClient: dot segments are not allowed in paths.");
    }
  }

  const params = new URLSearchParams(existing);
  if (query) {
    for (const [key, raw] of Object.entries(query)) {
      const values: readonly QueryValue[] = Array.isArray(raw) ? raw : [raw as QueryValue];
      for (const value of values) {
        if (value === undefined || value === null) continue;
        params.append(key, String(value));
      }
    }
  }
  const base = baseUrl.replace(/\/+$/, "");
  const search = params.toString();
  return `${base}/${pathname.replace(/^\/+/, "")}${search ? `?${search}` : ""}`;
}

function isRawBody(body: unknown): body is BodyInit {
  return (
    (typeof FormData !== "undefined" && body instanceof FormData) ||
    (typeof Blob !== "undefined" && body instanceof Blob) ||
    (typeof URLSearchParams !== "undefined" && body instanceof URLSearchParams) ||
    body instanceof ArrayBuffer ||
    ArrayBuffer.isView(body)
  );
}

function correlationFrom(headers: Headers): string | null {
  const value = headers.get(CORRELATION_HEADER);
  return value !== null && CORRELATION_ID_PATTERN.test(value) ? value : null;
}

type Method = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";

interface SendInput {
  method: Method;
  path: string;
  options: RequestOptions;
  body: unknown;
  idempotencyKey: string | undefined;
  accept: string;
}

/**
 * Browser/edge/Node API client for the platform error envelope.
 *
 * - Always `credentials: "same-origin"` and `X-Requested-With: XMLHttpRequest`.
 * - Unsafe methods require an idempotency key; it is never generated implicitly, because a
 *   key minted per attempt would defeat replay protection.
 * - Failures throw {@link ApiError}; caller aborts rethrow the original abort reason.
 */
export function createApiClient(options: ApiClientOptions): ApiClient {
  if (typeof options.baseUrl !== "string") {
    throw new TypeError("createApiClient: baseUrl must be a string.");
  }
  const fetchImpl: FetchLike =
    options.fetch ?? ((input, init) => globalThis.fetch(input, init));
  const clientTimeout = checkTimeout(options.timeoutMs ?? DEFAULT_TIMEOUT_MS, "createApiClient");
  let refreshInFlight: Promise<boolean> | null = null;

  async function attemptRefresh(error: ApiError): Promise<boolean> {
    const refresh = options.refreshSession;
    if (!refresh) return false;
    if (!refreshInFlight) {
      refreshInFlight = Promise.resolve()
        .then(() => refresh(error))
        .catch(() => false)
        .finally(() => {
          refreshInFlight = null;
        });
    }
    return refreshInFlight;
  }

  function buildHeaders(input: SendInput, hasJsonBody: boolean, keepContentType: boolean): Headers {
    const headers = new Headers();
    const extra = typeof options.headers === "function" ? options.headers() : options.headers;
    for (const source of [extra, input.options.headers]) {
      if (!source) continue;
      new Headers(source).forEach((value, name) => headers.set(name, value));
    }
    for (const name of RESERVED_HEADERS) headers.delete(name);
    // A caller Content-Type only describes a raw body. JSON bodies get ours, bodyless requests none,
    // and FormData must keep the multipart boundary that fetch generates.
    if (!keepContentType) headers.delete("Content-Type");
    if (!headers.has("Accept")) headers.set("Accept", input.accept);
    headers.set(REQUESTED_WITH_HEADER, REQUESTED_WITH_VALUE);
    if (hasJsonBody) headers.set("Content-Type", "application/json");
    if (input.idempotencyKey !== undefined) headers.set(IDEMPOTENCY_HEADER, input.idempotencyKey);
    return headers;
  }

  async function sendAttempt<R>(
    url: string,
    timeoutMs: number,
    input: SendInput,
    body: BodyInit | undefined,
    hasJsonBody: boolean,
    keepContentType: boolean,
    read: (response: Response) => Promise<R>,
    streamMode: boolean,
  ): Promise<{ readonly ok: true; readonly value: R } | { readonly ok: false; readonly error: ApiError }> {
    const headers = buildHeaders(input, hasJsonBody, keepContentType);
    const userSignal = input.options.signal;
    if (userSignal?.aborted) throw userSignal.reason;

    const controller = new AbortController();
    let timedOut = false;
    let timer: ReturnType<typeof setTimeout> | undefined =
      timeoutMs > 0
        ? setTimeout(() => {
            timedOut = true;
            controller.abort(new DOMException("The request timed out.", "TimeoutError"));
          }, timeoutMs)
        : undefined;
    const abortSignalCtor = AbortSignal as { any?: (signals: AbortSignal[]) => AbortSignal };
    const signalAny = typeof abortSignalCtor.any === "function" ? abortSignalCtor.any : undefined;
    const useSignalAny = userSignal !== undefined && signalAny !== undefined;
    const requestSignal =
      userSignal && signalAny ? signalAny([controller.signal, userSignal]) : controller.signal;
    const onAbort = (): void => controller.abort(userSignal?.reason);
    if (userSignal && !useSignalAny) {
      userSignal.addEventListener("abort", onAbort, { once: true });
    }

    const translate = (error: unknown): unknown => {
      if (isApiError(error)) return error;
      if (timedOut) {
        return new ApiError({ status: 0, errorCode: "TIMEOUT", message: "The request timed out.", cause: error });
      }
      if (userSignal?.aborted) return userSignal.reason ?? error;
      if (error instanceof TypeError) {
        return new ApiError({
          status: 0,
          errorCode: "NETWORK_ERROR",
          message: "The network request failed.",
          cause: error,
        });
      }
      return error;
    };

    let keepAbortLink = false;
    try {
      let response: Response;
      try {
        const init: RequestInit = {
          method: input.method,
          headers,
          credentials: "same-origin",
          signal: requestSignal,
        };
        if (body !== undefined) init.body = body;
        response = await fetchImpl(url, init);
      } catch (error) {
        throw translate(error);
      }

      if (!response.ok) {
        return { ok: false, error: await apiErrorFromResponse(response) };
      }

      if (streamMode) {
        if (timer !== undefined) {
          clearTimeout(timer);
          timer = undefined;
        }
        keepAbortLink = !useSignalAny;
      }

      try {
        return { ok: true, value: await read(response) };
      } catch (error) {
        keepAbortLink = false;
        throw translate(error);
      }
    } finally {
      if (timer !== undefined) clearTimeout(timer);
      if (!useSignalAny && !keepAbortLink) userSignal?.removeEventListener("abort", onAbort);
    }
  }

  async function send<R>(input: SendInput, read: (response: Response) => Promise<R>, streamMode = false): Promise<R> {
    const unsafe = input.method !== "GET";
    if (unsafe && !isValidIdempotencyKey(input.idempotencyKey)) {
      throw new TypeError(
        `ApiClient: ${input.method} requires a valid idempotencyKey (8-128 chars of A-Z a-z 0-9 . _ : -).`,
      );
    }
    const url = buildUrl(options.baseUrl, input.path, input.options.query);

    const timeoutMs =
      input.options.timeoutMs === undefined ? clientTimeout : checkTimeout(input.options.timeoutMs, "ApiClient");

    let body: BodyInit | undefined;
    let hasJsonBody = false;
    let keepContentType = false;
    if (unsafe && input.body !== undefined) {
      if (isRawBody(input.body)) {
        body = input.body;
        keepContentType = !(typeof FormData !== "undefined" && input.body instanceof FormData);
      } else {
        body = JSON.stringify(input.body);
        hasJsonBody = true;
      }
    }

    const first = await sendAttempt(url, timeoutMs, input, body, hasJsonBody, keepContentType, read, streamMode);
    if (first.ok) return first.value;

    let finalError = first.error;
    if (finalError.status === 401 && !input.options.skipAuthRefresh && options.refreshSession) {
      const refreshed = await attemptRefresh(finalError);
      if (refreshed) {
        const retried = await sendAttempt(url, timeoutMs, input, body, hasJsonBody, keepContentType, read, streamMode);
        if (retried.ok) return retried.value;
        finalError = retried.error;
      }
    }

    if (finalError.status === 401 && options.onUnauthorized) {
      try {
        options.onUnauthorized(finalError);
      } catch {
        /* a failing handler must not mask the ApiError */
      }
    }
    throw finalError;
  }

  async function readJson<T>(response: Response): Promise<T> {
    if (response.status === 204 || response.status === 205) return undefined as T;
    const text = await response.text();
    if (text.trim() === "") return undefined as T;
    try {
      return JSON.parse(text) as T;
    } catch {
      throw new ApiError({
        status: response.status,
        errorCode: "INVALID_RESPONSE",
        message: "The server returned an invalid response.",
        correlationId: correlationFrom(response.headers),
      });
    }
  }

  function json<T>(
    method: Method,
    path: string,
    body: unknown,
    opts: RequestOptions | undefined,
    key: string | undefined,
  ): Promise<T> {
    return send(
      { method, path, options: opts ?? {}, body, idempotencyKey: key, accept: "application/json" },
      (r) => readJson<T>(r),
    );
  }

  return {
    get: (path, opts) => json("GET", path, undefined, opts, undefined),
    post: (path, body, opts) => json("POST", path, body, opts, opts?.idempotencyKey),
    put: (path, body, opts) => json("PUT", path, body, opts, opts?.idempotencyKey),
    patch: (path, body, opts) => json("PATCH", path, body, opts, opts?.idempotencyKey),
    delete: (path, opts) => json("DELETE", path, opts?.body, opts, opts?.idempotencyKey),
    download: (path, opts = {}) => {
      const isPost = opts.method === "POST";
      return send(
        {
          method: isPost ? "POST" : "GET",
          path,
          options: opts,
          body: isPost ? opts.body : undefined,
          idempotencyKey: isPost ? opts.idempotencyKey : undefined,
          accept: "*/*",
        },
        async (response) => ({
          blob: await response.blob(),
          filename:
            filenameFromContentDisposition(response.headers.get("Content-Disposition")) ??
            sanitizeFilename(opts.fallbackFilename ?? "download") ??
            "download",
          contentType: response.headers.get("Content-Type"),
        }),
      );
    },
    stream: (path, opts = {}) => {
      const isPost = opts.method === "POST";
      return send(
        {
          method: isPost ? "POST" : "GET",
          path,
          options: opts,
          body: isPost ? opts.body : undefined,
          idempotencyKey: isPost ? opts.idempotencyKey : undefined,
          accept: opts.accept ?? "text/event-stream",
        },
        async (response) => response,
        true,
      );
    },
  };
}
