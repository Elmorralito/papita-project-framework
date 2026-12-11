import { isApiError } from "./errors.js";

/** react-hook-form compatible entry: `setError(entry.name, { message: entry.message })`. */
export interface ServerFieldError {
  name: string;
  message: string;
  /** Backend validation type (e.g. `missing`, `string_too_short`), when provided. */
  type?: string;
}

export interface MappedServerErrors {
  /** First message per field, keyed by form field name. */
  fields: Record<string, string>;
  /** Every field error in server order (react-hook-form `setError` friendly). */
  entries: ServerFieldError[];
  /** Messages that could not be attached to a field. */
  formErrors: string[];
}

export interface MapServerErrorsOptions {
  /** Remap API paths (`address.city`) onto form field names (`city`). */
  fieldMap?: Readonly<Record<string, string>>;
  /**
   * Accept nested API paths that have no `fieldMap` entry as dotted form names.
   * Defaults to `true` (react-hook-form understands dotted names).
   */
  allowNested?: boolean;
}

const LOCATION_PREFIXES = new Set(["body", "query", "path", "header", "cookie"]);
const FORBIDDEN_SEGMENTS = new Set(["__proto__", "prototype", "constructor"]);

/** Turn a backend `loc` (`["body", "items", 0, "name"]`) into a dotted path (`items.0.name`). */
export function locToPath(loc: unknown): string | null {
  if (!Array.isArray(loc)) return null;
  const parts = loc
    .filter((s): s is string | number => typeof s === "string" || typeof s === "number")
    .map(String);
  const start = parts.length > 0 && LOCATION_PREFIXES.has(parts[0]!) ? 1 : 0;
  const rest = parts.slice(start).filter((p) => p !== "");
  if (rest.length === 0 || rest.some((p) => FORBIDDEN_SEGMENTS.has(p))) return null;
  return rest.join(".");
}

function extractItems(source: unknown): unknown[] {
  if (isApiError(source)) return extractItems(source.details);
  if (Array.isArray(source)) return source;
  if (source !== null && typeof source === "object") {
    const record = source as Record<string, unknown>;
    if (Array.isArray(record["errors"])) return record["errors"];
    if (Array.isArray(record["detail"])) return record["detail"];
  }
  return [];
}

/**
 * Map backend validation details onto form fields.
 *
 * Accepts an `ApiError`, its `details` object (`{ errors: [{ loc, msg, type }] }`), a legacy
 * `{ detail: [...] }` body, or the bare item array.
 */
export function mapServerErrors(source: unknown, options: MapServerErrorsOptions = {}): MappedServerErrors {
  const fieldMap = options.fieldMap ?? {};
  const allowNested = options.allowNested ?? true;
  const fields: Record<string, string> = Object.create(null) as Record<string, string>;
  const entries: ServerFieldError[] = [];
  const formErrors: string[] = [];

  for (const item of extractItems(source)) {
    if (item === null || typeof item !== "object") continue;
    const record = item as Record<string, unknown>;
    const message = record["msg"] ?? record["message"];
    if (typeof message !== "string" || message.trim() === "") continue;
    const type = typeof record["type"] === "string" ? record["type"] : undefined;

    const path = locToPath(record["loc"]);
    const mapped = path === null ? undefined : Object.hasOwn(fieldMap, path) ? fieldMap[path] : undefined;
    const name = mapped ?? (path !== null && (allowNested || !path.includes(".")) ? path : null);

    if (name === null || name === "") {
      formErrors.push(path === null ? message : `${path}: ${message}`);
      continue;
    }
    entries.push(type === undefined ? { name, message } : { name, message, type });
    if (!(name in fields)) fields[name] = message;
  }

  return { fields: { ...fields }, entries, formErrors };
}
