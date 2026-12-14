/**
 * Zod schemas for wire formats shared with the Python platform. Use them at the boundary:
 * to check a response body before trusting it, and to parse query strings before they reach a
 * query key or an API call.
 */

import { CORRELATION_ID_PATTERN } from "@papita/web-core";
import { z } from "zod";

/** Error codes are upper snake case, as produced by `papita.core.errors`. */
export const ERROR_CODE_PATTERN = /^[A-Z][A-Z0-9_]{0,63}$/;

/** Mirrors `papita.core.pagination`: default and maximum page sizes. */
export const DEFAULT_PAGE_LIMIT = 50;
export const MAX_PAGE_LIMIT = 200;
export const MAX_CURSOR_LENGTH = 2048;

/** Canonical decimal string, the form money is carried in (see `papita.core.money`). */
export const DECIMAL_STRING_PATTERN = /^-?\d+(\.\d+)?$/;

/** The canonical error envelope (ADR-0005). `correlation_id` is `null` when none was attached. */
export const errorEnvelopeSchema = z.object({
  error: z.object({
    error_code: z.string().regex(ERROR_CODE_PATTERN),
    message: z.string().max(1000),
    details: z.record(z.string(), z.unknown()).default({}),
    correlation_id: z.string().regex(CORRELATION_ID_PATTERN).nullable(),
  }),
});

export type ErrorEnvelope = z.infer<typeof errorEnvelopeSchema>;

/**
 * Query parameters for a cursor-paginated list. Values from a URL are strings, so they are coerced;
 * anything out of range is rejected rather than clamped.
 */
export const pageQuerySchema = z.object({
  limit: z.coerce.number().int().min(1).max(MAX_PAGE_LIMIT).default(DEFAULT_PAGE_LIMIT),
  cursor: z.string().min(1).max(MAX_CURSOR_LENGTH).optional(),
});

export type PageQuery = z.infer<typeof pageQuerySchema>;

/** One page of a cursor-paginated list. `next_cursor` is `null` on the last page. */
export function pageSchema<T extends z.ZodType>(item: T) {
  return z.object({
    items: z.array(item),
    next_cursor: z.string().max(MAX_CURSOR_LENGTH).nullable(),
    meta: z.record(z.string(), z.unknown()).default({}),
  });
}

/** A money amount in canonical decimal form, such as `"1234.50"`. */
export const decimalStringSchema = z.string().max(40).regex(DECIMAL_STRING_PATTERN);
