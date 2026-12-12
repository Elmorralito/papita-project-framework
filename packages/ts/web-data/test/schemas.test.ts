import { describe, expect, it } from "vitest";
import { z } from "zod";

import {
  DEFAULT_PAGE_LIMIT,
  MAX_PAGE_LIMIT,
  decimalStringSchema,
  errorEnvelopeSchema,
  pageQuerySchema,
  pageSchema,
} from "../src/index.js";

const envelope = (overrides: Record<string, unknown> = {}) => ({
  error: {
    error_code: "CONFLICT",
    message: "Already exists.",
    details: {},
    correlation_id: "req-abc12345",
    ...overrides,
  },
});

describe("errorEnvelopeSchema", () => {
  it("accepts the canonical envelope the platform emits", () => {
    expect(errorEnvelopeSchema.parse(envelope())).toMatchObject({ error: { error_code: "CONFLICT" } });
  });

  it("accepts a null correlation id, as the platform does when none is attached", () => {
    expect(errorEnvelopeSchema.safeParse(envelope({ correlation_id: null })).success).toBe(true);
  });

  it("defaults missing details to an empty object", () => {
    const body = { error: { error_code: "CONFLICT", message: "x", correlation_id: null } };
    expect(errorEnvelopeSchema.parse(body)).toEqual({ error: { ...body.error, details: {} } });
  });

  it.each([
    ["lower-case error code", envelope({ error_code: "conflict" })],
    ["message over 1000 characters", envelope({ message: "m".repeat(1001) })],
    ["malformed correlation id", envelope({ correlation_id: "x" })],
    ["missing error object", { code: "CONFLICT" }],
  ])("rejects %s", (_label, body) => {
    expect(errorEnvelopeSchema.safeParse(body).success).toBe(false);
  });
});

describe("pageQuerySchema", () => {
  it("applies the platform default limit when none is given", () => {
    expect(pageQuerySchema.parse({})).toEqual({ limit: DEFAULT_PAGE_LIMIT });
  });

  it("coerces a limit that arrived as a URL string", () => {
    expect(pageQuerySchema.parse({ limit: "25", cursor: "abc" })).toEqual({ limit: 25, cursor: "abc" });
  });

  it("rejects a limit above the platform maximum instead of clamping it", () => {
    expect(pageQuerySchema.safeParse({ limit: String(MAX_PAGE_LIMIT + 1) }).success).toBe(false);
  });

  it.each([["0"], ["-1"], ["2.5"], ["abc"], [""]])("rejects limit %j", (limit) => {
    expect(pageQuerySchema.safeParse({ limit }).success).toBe(false);
  });

  it("rejects an empty or oversized cursor", () => {
    expect(pageQuerySchema.safeParse({ cursor: "" }).success).toBe(false);
    expect(pageQuerySchema.safeParse({ cursor: "c".repeat(2049) }).success).toBe(false);
  });
});

describe("pageSchema", () => {
  const item = z.object({ id: z.string(), name: z.string() });
  const page = pageSchema(item);

  it("parses a page with a next cursor", () => {
    expect(page.parse({ items: [{ id: "1", name: "a" }], next_cursor: "next" })).toEqual({
      items: [{ id: "1", name: "a" }],
      next_cursor: "next",
      meta: {},
    });
  });

  it("accepts a null next cursor on the last page", () => {
    expect(page.safeParse({ items: [], next_cursor: null }).success).toBe(true);
  });

  it("validates every item against the item schema", () => {
    expect(page.safeParse({ items: [{ id: 1 }], next_cursor: null }).success).toBe(false);
  });
});

describe("decimalStringSchema", () => {
  it.each(["0", "1234.5", "-0.25", "100"])("accepts canonical %s", (value) => {
    expect(decimalStringSchema.safeParse(value).success).toBe(true);
  });

  it.each(["1,5", "1.2.3", "1e3", " 1", "", "NaN", "1".repeat(41)])("rejects %j", (value) => {
    expect(decimalStringSchema.safeParse(value).success).toBe(false);
  });
});
